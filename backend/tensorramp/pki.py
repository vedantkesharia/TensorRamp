"""Private certificate authority for worker transport. Keys stay in private project-local files.

A signing request contributes only its public key. Name, purpose and lifetime are always set here, so a worker cannot
ask for another identity, a server certificate or a certificate authority.
"""
import hashlib
import ipaddress
import os
import ssl
import stat
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_DAYS = 365
MAX_SERVER_DAYS = 90
MAX_WORKER_SECONDS = 7 * 86400
MAX_CSR_BYTES = 8192
SKEW = timedelta(seconds=60)
# TLS 1.2 is the minimum because the project interpreter's library has nothing newer; 1.3 is used where available.
CIPHERS = "ECDHE+AESGCM:ECDHE+CHACHA20"


def worker_uri(agent_id, generation):
    return f"urn:tensorramp:worker:{agent_id}:{generation}"


def private_directory(path, *, create=False):
    path = Path(path)
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Key directory must exist, be a real directory and be private (mode 0700)")
    return path


def write_private(path, data):
    """Replace a file atomically; it is never readable by others, not even briefly."""
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=".new-", dir=path.parent)  # mkstemp creates mode 0600
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data if isinstance(data, bytes) else data.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Private file must be a regular file with mode 0600")
        return stream.read(65536)


def new_key():
    return ec.generate_private_key(ec.SECP256R1())


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def load_key(pem):
    return serialization.load_pem_private_key(pem, None)


def pem(certificate):
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


def fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def public_key_sha256(key):
    return hashlib.sha256(key.public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()


def signing_request(key):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "tensorramp-worker")])
    return x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, hashes.SHA256()).public_bytes(
        serialization.Encoding.PEM).decode()


def _name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _usage(**enabled):
    names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
             "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{name: enabled.get(name, False) for name in names})


class Authority:
    def __init__(self, certificate, key):
        self.certificate, self._key = certificate, key

    @classmethod
    def create(cls, directory, *, common_name="TensorRamp local worker CA", only=None):
        """Create a new authority. Refuses to overwrite: every issued certificate would stop working. `only` limits the names it may sign."""
        directory = private_directory(directory, create=True)
        if (directory / "ca.key").exists() or (directory / "ca.pem").exists():
            raise FileExistsError("A certificate authority already exists here")
        key, now = new_key(), datetime.now(timezone.utc)
        name = _name(common_name)
        builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                       .serial_number(x509.random_serial_number()).not_valid_before(now - SKEW)
                       .not_valid_after(now + timedelta(days=CA_DAYS))
                       .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                       .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
                       .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False))
        if only is not None:
            builder = builder.add_extension(x509.NameConstraints(permitted_subtrees=only, excluded_subtrees=None), critical=True)
        certificate = builder.sign(key, hashes.SHA256())
        write_private(directory / "ca.key", key_pem(key))
        write_private(directory / "ca.pem", pem(certificate))
        return cls(certificate, key)

    @classmethod
    def load(cls, directory):
        directory = private_directory(directory)
        return cls(x509.load_pem_x509_certificate(read_private(directory / "ca.pem")),
                   load_key(read_private(directory / "ca.key")))

    def _issue(self, public_key, common_name, names, usage, lifetime, now=None):
        now = now or datetime.now(timezone.utc)
        end = min(now + lifetime, self.certificate.not_valid_after_utc)
        if end <= now:
            raise ValueError("Certificate authority has expired")
        issuer = self.certificate.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        return (x509.CertificateBuilder().subject_name(_name(common_name)).issuer_name(self.certificate.subject)
                .public_key(public_key).serial_number(x509.random_serial_number())
                .not_valid_before(now - SKEW).not_valid_after(end)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(_usage(digital_signature=True), critical=True)
                .add_extension(x509.ExtendedKeyUsage([usage]), critical=True)
                .add_extension(x509.SubjectAlternativeName(names), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(issuer), critical=False)
                .sign(self._key, hashes.SHA256()))

    def issue_server(self, hosts, days=30):
        if not hosts or type(days) is not int or not 1 <= days <= MAX_SERVER_DAYS:
            raise ValueError("A server certificate needs a host name and at most 90 days")
        names = []
        for host in hosts:
            try:
                names.append(x509.IPAddress(ipaddress.ip_address(host)))
            except ValueError:
                names.append(x509.DNSName(host))
        key = new_key()
        return key_pem(key) + pem(self._issue(key.public_key(), "tensorramp-control-plane", names,
                                              ExtendedKeyUsageOID.SERVER_AUTH, timedelta(days=days))).encode()

    def issue_worker(self, csr_pem, agent_id, generation, lifetime_seconds):
        if type(lifetime_seconds) is not int or not 1 <= lifetime_seconds <= MAX_WORKER_SECONDS:
            raise ValueError("Invalid worker certificate lifetime")
        return self._issue(request_key(csr_pem), "tensorramp-worker",
                           [x509.UniformResourceIdentifier(worker_uri(agent_id, generation))],
                           ExtendedKeyUsageOID.CLIENT_AUTH, timedelta(seconds=lifetime_seconds))


def request_key(csr_pem):
    """The public key of a valid request, after checking that the sender holds the private key."""
    if not isinstance(csr_pem, str) or len(csr_pem) > MAX_CSR_BYTES:
        raise ValueError("Invalid certificate request")
    try:
        request = x509.load_pem_x509_csr(csr_pem.encode("ascii"))
        key = request.public_key()
        valid = request.is_signature_valid
    except Exception as error:
        raise ValueError("Invalid certificate request") from error
    if not valid or not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise ValueError("Worker certificates require a P-256 key")
    return key


def _harden(context):
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers(CIPHERS)
    context.options |= ssl.OP_NO_COMPRESSION | getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    return context


def server_context(ca_file, identity_file, *, client_certificates=True):
    context = _harden(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER))
    context.options |= ssl.OP_NO_TICKET  # every connection proves its identity again
    context.load_cert_chain(identity_file)
    if client_certificates:
        context.load_verify_locations(ca_file)
        context.verify_mode = ssl.CERT_REQUIRED
    return context


def client_context(ca_file, identity_file=None):
    """Trusts only the given authority, never the system's certificate store. Host names are always checked."""
    context = _harden(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    context.load_verify_locations(ca_file)
    if identity_file is not None:
        context.load_cert_chain(identity_file)
    return context
