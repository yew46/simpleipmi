import hashlib
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from exoanchor_toolkit.errors import ToolkitError
from exoanchor_toolkit.tls_transport import verified_tls_context


class TlsPairingErrorTests(unittest.TestCase):
    def test_missing_certificate_is_a_contextual_toolkit_error(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "missing.pem"
            with self.assertRaisesRegex(ToolkitError, "pairing certificate.*missing.pem"):
                verified_tls_context(str(path))

    def test_malformed_pairing_files_do_not_leak_raw_parser_errors(self):
        cases = {
            "non-ascii": b"\xff\xfe",
            "not-pem": b"not a certificate",
            "multiple": b"-----BEGIN CERTIFICATE-----\n" * 2,
            "bad-encoding": b"-----BEGIN CERTIFICATE-----\nA\n-----END CERTIFICATE-----\n",
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "device.pem"
            for name, contents in cases.items():
                with self.subTest(case=name):
                    path.write_bytes(contents)
                    with self.assertRaisesRegex(ToolkitError, "pairing certificate"):
                        verified_tls_context(str(path))

    def test_invalid_certificate_structure_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "device.pem"
            path.write_text(ssl.DER_cert_to_PEM_cert(b"not a DER certificate"))
            with self.assertRaisesRegex(ToolkitError, "pairing certificate"):
                verified_tls_context(str(path))

    def test_pairing_still_requires_certificate_verification(self):
        certificate = b"synthetic certificate for context wiring"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "device.pem"
            path.write_text(ssl.DER_cert_to_PEM_cert(certificate))
            with patch("exoanchor_toolkit.tls_transport.ssl.create_default_context",
                       return_value=context) as create:
                result, digest = verified_tls_context(str(path))
        create.assert_called_once_with(cafile=str(path))
        self.assertIs(result, context)
        self.assertEqual(digest, hashlib.sha256(certificate).digest())
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertFalse(context.check_hostname)

    def test_unpaired_context_uses_normal_trust_and_hostname_checks(self):
        context, digest = verified_tls_context()
        self.assertIsNone(digest)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)


if __name__ == "__main__":
    unittest.main()
