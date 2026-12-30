"""Settings file for MLflow's own web server (gunicorn): it answers only requests that were made to this machine by name, with the password.

MLflow 2 has no login and no list of allowed hosts. Without this check a website could point its own name at 127.0.0.1 and then read or
delete runs through the browser of someone who has the page open (DNS rebinding). Uses the standard library only, because it runs in MLflow's environment.

The password comes from the private file named in TENSORRAMP_MLFLOW_PASSWORD_FILE; the user is always "tensorramp". It keeps out other accounts of
this machine and other containers of a Pod. It does not keep out a program of the same user, which can read the file. If the variable is set but the
file is missing or too short, the server does not start.

MLflow 2 keeps routes that read and write files as its own user, wherever a run says that its files are, even with --no-serve-artifacts. So only
the calls below pass: looking at experiments and runs, and what TensorRamp's publisher writes. We store no files and no models in MLflow."""
import base64
import hmac
import os
import re
from urllib.parse import urlsplit

LOCAL = {"127.0.0.1", "localhost", "::1"}

PAGE = re.compile(r"/|/health|/version|/static-files/[A-Za-z0-9._/@~+-]+")
CALL = re.compile(r"/(?:ajax-)?api/[23]\.0/mlflow/([a-z/-]+)")
READ = {"experiments/get", "experiments/get-by-name", "experiments/search", "runs/get", "metrics/get-history", "metrics/get-history-bulk",
        "metrics/get-history-bulk-interval", "registered-models/search", "model-versions/search"}
WRITE = {"experiments/search", "experiments/search-datasets", "experiments/create", "experiments/set-experiment-tag", "runs/search", "runs/create", "runs/update",
         "runs/set-tag", "runs/log-batch", "runs/log-metric", "runs/log-parameter", "logged-models/search"}


def wanted(method, path):
    """Whether a page or a call is one that we use. The path is compared exactly: another spelling is another path, and refused."""
    call = CALL.fullmatch(path)
    if method in ("GET", "HEAD"):
        return bool(PAGE.fullmatch(path)) and ".." not in path or bool(call) and call[1] in READ
    return method == "POST" and bool(call) and call[1] in WRITE


def expected():
    """The header of a correct login, or None if no password is configured."""
    path = os.environ.get("TENSORRAMP_MLFLOW_PASSWORD_FILE")
    if not path:
        return None
    with open(path, encoding="utf-8") as source:
        password = source.read().strip()
    if len(password) < 20:
        raise RuntimeError("The MLflow password is missing or too short")
    return "Basic " + base64.b64encode(("tensorramp:" + password).encode()).decode()


def name(address):
    try:
        return urlsplit("//" + address).hostname
    except ValueError:
        return None


def guard(application, login=None):
    def refuse(start_response, status, *headers):
        body = status.partition(" ")[2].encode() + b"\n"
        start_response(status, [("Content-Type", "text/plain"), ("Content-Length", str(len(body))), *headers])
        return [body]

    def answer(environ, start_response):
        origin = environ.get("HTTP_ORIGIN")
        if name(environ.get("HTTP_HOST", "")) in LOCAL and (origin is None or name(origin.partition("://")[2]) in LOCAL):
            given = environ.get("HTTP_AUTHORIZATION", "")
            # Only the bare sign of life is open: the console and the probes of Kubernetes ask for it.
            if (login is None or hmac.compare_digest(given.encode("utf-8", "replace"), login.encode())
                    or environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/health"):
                if wanted(environ.get("REQUEST_METHOD"), environ.get("PATH_INFO", "")):
                    return application(environ, start_response)
                return refuse(start_response, "403 Forbidden")
            return refuse(start_response, "401 Unauthorized", ("WWW-Authenticate", 'Basic realm="TensorRamp MLflow"'))
        return refuse(start_response, "403 Forbidden")
    return answer


def post_worker_init(worker):
    worker.wsgi = guard(worker.wsgi, expected())
