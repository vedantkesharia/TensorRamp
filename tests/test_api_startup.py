"""Exercise FastAPI lifespan and a real refused PostgreSQL connection."""
import socket

from fastapi.testclient import TestClient

from tensorramp.app import create_app


def test_startup_without_database():
    # Reserve a loopback TCP port without listening, so no service can accept
    # the application's attempted connection during this test.
    with socket.socket() as unavailable:
        unavailable.bind(('127.0.0.1', 0))
        port = unavailable.getsockname()[1]
        url = f'postgresql+psycopg://tensorramp:placeholder@127.0.0.1:{port}/tensorramp_test'
        with TestClient(create_app(url)) as client:
            assert client.get('/health').json() == {'status': 'ok'}
            response = client.get('/ready')
            assert response.status_code == 503
            assert response.json() == {'detail': 'Database unavailable'}
