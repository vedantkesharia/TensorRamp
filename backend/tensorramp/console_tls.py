"""Certificate of the console for HTTPS on this machine or in a private network.

It comes from an authority of its own, never the one for workers: a browser that trusts the console must not thereby accept a worker's
certificate, nor a worker server a browser's. The authority may only sign the names it was created for (name constraints), so trusting it
does not let its key speak for any other site. Nothing here changes what the system or a browser trusts; a person decides that.
"""
import ipaddress
import re
from datetime import datetime, timedelta, timezone

from cryptography import x509

from . import pki

DAYS = 90
RENEW_BEFORE = timedelta(days=21)
NAME = "TensorRamp console CA"
_HOST = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")


def host_name(value):
    """A name or address as it appears in a certificate; a public address is refused."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not _HOST.fullmatch(value) or re.fullmatch(r"[\d.]+", value):
            raise ValueError("The host must be a plain name in small letters, or an address") from None
        return x509.DNSName(value)
    if not (address.is_loopback or address.is_private) or address.is_unspecified or address.is_link_local:
        raise ValueError("Only an address of this machine or of a private network is accepted")
    return x509.IPAddress(address)


def _allowed(name):
    if isinstance(name, x509.DNSName):
        return name
    return x509.IPAddress(ipaddress.ip_network(name.value))


def ensure(directory, host):
    """(certificate, what was done). Creates what is missing and renews in time; an authority for another name is never replaced."""
    name = host_name(host)
    directory = pki.private_directory(directory, create=True)
    done = "valid"
    if not (directory / "ca.key").exists():
        pki.Authority.create(directory, common_name=NAME, only=[_allowed(name)])
        done = "created"
    authority = pki.Authority.load(directory)
    allowed = authority.certificate.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees
    if _allowed(name) not in allowed:
        raise ValueError("The console's authority was created for another name. Move its directory away first; browsers must then trust the new one")
    path = directory / "server.pem"
    if path.exists():
        found = x509.load_pem_x509_certificate(pki.read_private(path))
        if found.not_valid_after_utc - datetime.now(timezone.utc) > RENEW_BEFORE:
            return found, done
        done = "renewed"
    pki.write_private(path, authority.issue_server([host], days=DAYS))
    return x509.load_pem_x509_certificate(pki.read_private(path)), done


def certificate(content):
    return x509.load_pem_x509_certificate(content)


def own(content, host, now=None):
    """The same content, if it is a usable certificate with its key for this name."""
    from cryptography.hazmat.primitives import serialization
    found, now = certificate(content), now or datetime.now(timezone.utc)
    key = serialization.load_pem_private_key(content, None)
    form = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if key.public_key().public_bytes(*form) != found.public_key().public_bytes(*form):
        raise ValueError("The key does not belong to the certificate")
    if not found.not_valid_before_utc <= now < found.not_valid_after_utc:
        raise ValueError("The certificate is not valid today")
    names = found.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if host_name(host) not in list(names):
        raise ValueError(f"The certificate is not for {host}")
    return content
