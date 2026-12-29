"""Settings file for MLflow's own web server (gunicorn): it answers only requests that were made to this machine by name.

MLflow 2 has no login and no list of allowed hosts. Without this check a website could point its own name at 127.0.0.1 and then read or
delete runs through the browser of someone who has the page open (DNS rebinding). Uses the standard library only, because it runs in MLflow's environment."""
from urllib.parse import urlsplit

LOCAL = {"127.0.0.1", "localhost", "::1"}


def name(address):
    try:
        return urlsplit("//" + address).hostname
    except ValueError:
        return None


def guard(application):
    def answer(environ, start_response):
        origin = environ.get("HTTP_ORIGIN")
        if name(environ.get("HTTP_HOST", "")) in LOCAL and (origin is None or name(origin.partition("://")[2]) in LOCAL):
            return application(environ, start_response)
        start_response("403 Forbidden", [("Content-Type", "text/plain"), ("Content-Length", "10")])
        return [b"Forbidden\n"]
    return answer


def post_worker_init(worker):
    worker.wsgi = guard(worker.wsgi)
