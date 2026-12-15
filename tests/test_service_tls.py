"""Verify custom service trust independently of proxy environment variables."""

import asyncio
import datetime
import ipaddress
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from platform_core.http_client import (
    ServiceTransportPool, correlation_id_var, service_tls_context,
)


def test_service_bundle_checks_identity_and_chain(tmp_path, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(minutes=10))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    bundle = tmp_path / "ca.crt"
    bundle.write_bytes(cert.public_bytes(pem))
    private = tmp_path / "test.key"
    private.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(bundle, private)

    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append((self.client_address, self.headers))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.send_header("Set-Cookie", "session=first; Secure; Path=/")
            self.end_headers()

    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"https://127.0.0.1:{server.server_port}/"
            with httpx.Client(verify=service_tls_context(), trust_env=False) as client:
                assert client.get(url).status_code == 200
            # Force a fresh TLS handshake for the negative SNI check.
            with httpx.Client(verify=service_tls_context(), trust_env=False) as client:
                with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                    client.get(url, extensions={"sni_hostname": "wrong.invalid"})
            requests.clear()

            async def exercise():
                pool = ServiceTransportPool()
                assert pool.borrow() is None
                async with pool.lifespan():
                    for identity in ("first", "second"):
                        token = correlation_id_var.set(identity)
                        try:
                            async with pool.client() as client:
                                result = await client.get(url, headers={"Authorization": f"Bearer {identity}"})
                                assert result.status_code == 200
                        finally:
                            correlation_id_var.reset(token)
                assert pool.borrow() is None

            asyncio.run(exercise())
            first, second = requests
            assert first[0] == second[0]  # Same TCP connection, separate HTTP client state.
            assert first[1]["X-Correlation-ID"] == "first"
            assert second[1]["Authorization"] == "Bearer second"
            assert second[1]["X-Correlation-ID"] == "second"
            assert "Cookie" not in second[1]
            monkeypatch.delenv("SSL_CERT_FILE")
            with httpx.Client(verify=service_tls_context(), trust_env=False) as client:
                with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                    client.get(url)
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_pool_releases_slots_on_cancellation_and_bounds_wait():
    async def exercise():
        pool = ServiceTransportPool(max_operations=1)
        entered = asyncio.Event()

        async def hold():
            async with pool.client():
                entered.set()
                await asyncio.Event().wait()

        async with pool.lifespan():
            holder = asyncio.create_task(hold())
            await asyncio.wait_for(entered.wait(), 3)
            try:
                with pytest.raises(httpx.PoolTimeout):
                    async with pool.client(timeout=0.01):
                        pytest.fail("A second borrower entered a full pool")
            finally:
                holder.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await holder
            async with pool.client(timeout=1) as client:
                assert not client.is_closed
        assert pool.borrow() is None

    asyncio.run(exercise())
