"""A mail server for tests: takes messages on this machine, keeps them in memory and delivers nothing.

It speaks just enough SMTP for Python's own client, with real TLS and a real login, so that the sender is tested without any outside
service. `script` lets a test change its behaviour: "take", "later" (451 for everything), "no-starttls".
"""
import base64
import email
import email.policy
import socketserver
import ssl
import threading


class Receiver(socketserver.ThreadingTCPServer):
    daemon_threads, allow_reuse_address = True, True

    def __init__(self, port=0, *, identity=None, implicit=False, login=None, address="127.0.0.1"):
        """identity: PEM file with certificate and key; implicit: TLS from the first byte; login: (name, password), only taken under TLS."""
        self.context, self.implicit, self.login = None, implicit, login
        if identity:
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(identity)
        self.messages, self.commands, self.refused, self.script = [], [], set(), "take"  # messages: (sender, recipients, message, encrypted)
        super().__init__((address, port), Handler)
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()

    def handle_error(self, request, address):
        pass  # a client that breaks off the handshake is part of the tests


class Handler(socketserver.BaseRequestHandler):
    def say(self, text):
        self.stream.sendall(text.encode() + b"\r\n")

    def handle(self):
        server, self.stream, encrypted = self.server, self.request, False
        self.stream.settimeout(10)
        if server.implicit:
            self.stream, encrypted = server.context.wrap_socket(self.stream, server_side=True), True
        known, sender, recipients, lines = server.login is None, None, [], self.stream.makefile("rb")
        self.say("220 test")
        while line := lines.readline(4096):
            text = line.decode("ascii", "replace").strip()
            word = text.split(" ")[0].upper()
            server.commands.append(word)  # never the arguments, which can be a password
            if word == "QUIT":
                return self.say("221 bye")
            if word == "EHLO":
                offers = (["STARTTLS"] if server.context and not encrypted and server.script != "no-starttls" else []) + (["AUTH PLAIN"] if server.login and encrypted else [])
                for place, offer in enumerate(["test", *offers]):
                    self.say(f"250{'-' if place < len(offers) else ' '}{offer}")
            elif word == "STARTTLS" and server.context and not encrypted:
                self.say("220 go")
                self.stream, encrypted = server.context.wrap_socket(self.stream, server_side=True), True
                lines = self.stream.makefile("rb")
            elif word == "AUTH":
                given = tuple(base64.b64decode(text.split(" ")[-1]).decode().split("\0")[1:])
                known = encrypted and given == server.login
                self.say("235 ok" if known else "535 no")
            elif not known:
                self.say("530 log in first")
            elif server.script == "later":
                self.say("451 later")
            elif word == "MAIL":
                sender, recipients = text[10:].split(">")[0].lstrip("<"), []
                self.say("250 ok")
            elif word == "RCPT":
                address = text[8:].split(">")[0].lstrip("<")
                if address in server.refused:
                    self.say("550 unknown")
                else:
                    recipients.append(address)
                    self.say("250 ok")
            elif word == "DATA":
                self.say("354 go")
                content = b""
                while (part := lines.readline()) not in (b".\r\n", b""):
                    content += part[1:] if part.startswith(b"..") else part
                server.messages.append((sender, recipients, email.message_from_bytes(content, policy=email.policy.default), encrypted))
                self.say("250 taken")
            else:
                self.say("250 ok" if word in ("RSET", "NOOP") else "502 unknown")
