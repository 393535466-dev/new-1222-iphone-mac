"""只在新应用数据目录生成私有 CA 与本地地址叶证书。"""
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile

from .auth import atomic_json
from .network import BONJOUR_HOSTNAME, is_local_address


class LiveTLS:
    """New handshakes use the latest context without replacing the listener."""
    def __init__(self, context, fixed_host=None, fixed_context=None):
        self.listener = self.current = context
        self.fixed_host = fixed_host
        self.fixed_context = fixed_context
        context.sni_callback = self._select_context

    def _select_context(self, connection, server_name, original):
        context = self.current
        if self.fixed_context and server_name and server_name.lower() == self.fixed_host:
            context = self.fixed_context
        if context is not original:
            connection.context = context


def prepare_tls(data_dir, addresses):
    parsed = {ipaddress.ip_address(value) for value in addresses}
    if not parsed or not all(map(is_local_address, parsed)):
        raise ValueError("本地证书只允许回环、内网、链路本地或运营商共享地址")
    wanted = {"ips": sorted(str(value) for value in parsed), "dns": ["localhost"]}
    return _prepare(Path(data_dir) / "tls", wanted, "掌控 Local CA", "permitted;DNS:localhost")


def prepare_fixed_tls(data_dir, hostname):
    if not BONJOUR_HOSTNAME.fullmatch(hostname):
        raise ValueError("固定入口须使用本机的 Bonjour 名称")
    # Keep the already trusted IP CA intact. This root is for one DNS name only.
    constraints = (
        f"permitted;DNS:{hostname},excluded;DNS:.{hostname},"
        "excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0"
    )
    wanted = {"ips": [], "dns": [hostname]}
    return _prepare(Path(data_dir) / "tls" / "bonjour" / hostname, wanted, "掌控 固定链接 CA", constraints)


def _prepare(directory, wanted, ca_name, constraints):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    ca_key, ca_cert = directory / "ca.key", directory / "ca.crt"
    leaf_key, leaf_cert = directory / "server.key", directory / "server.crt"
    manifest = directory / "addresses.json"
    def run(*args):
        result = subprocess.run(["/usr/bin/openssl"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=10)
        if result.returncode:
            raise RuntimeError("本次本地证书生成失败，请检查新应用数据目录权限")
    if not ca_key.exists() or not ca_cert.exists():
        if ca_key.exists() or ca_cert.exists():
            raise RuntimeError("本次 CA 文件不完整；请备份新应用数据后修复，未覆盖证书")
        config = directory / "ca.cnf"
        config.write_text(f"[req]\ndistinguished_name=dn\nx509_extensions=ca\nprompt=no\n[dn]\nCN={ca_name}\n[ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\nnameConstraints=critical,{constraints}\n", encoding="utf-8")
        run("req", "-utf8", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "3650", "-keyout", str(ca_key), "-out", str(ca_cert), "-config", str(config))
        os.chmod(str(ca_key), 0o600)
    reuse = leaf_key.exists() and leaf_cert.exists() and manifest.exists()
    if reuse:
        reuse = json.loads(manifest.read_text()) == wanted
        if reuse:
            reuse = subprocess.run(["/usr/bin/openssl", "x509", "-in", str(leaf_cert), "-checkend", "86400", "-noout"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0

    def load(cert, key):
        run("verify", "-CAfile", str(ca_cert), str(cert))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(cert), str(key))
        return context

    if reuse:
        return load(leaf_cert, leaf_key), ca_cert

    # Keep the trusted CA and leaf key; stage the replacement before publishing it.
    with tempfile.TemporaryDirectory(prefix="leaf-", dir=directory) as staging:
        staged = Path(staging)
        config = staged / "server.cnf"
        san = ",".join(["DNS:" + name for name in wanted["dns"]] + ["IP:" + value for value in wanted["ips"]])
        config.write_text("[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=掌控\n[leaf]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=" + san + "\n", encoding="utf-8")
        csr, cert = staged / "server.csr", staged / "server.crt"
        key = leaf_key if leaf_key.is_file() else staged / "server.key"
        key_options = ("-key", str(key)) if key == leaf_key else ("-newkey", "rsa:2048", "-nodes", "-keyout", str(key))
        run("req", "-utf8", "-new", *key_options, "-sha256", "-out", str(csr), "-config", str(config))
        run("x509", "-req", "-in", str(csr), "-CA", str(ca_cert), "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(cert), "-days", "365", "-sha256", "-extfile", str(config), "-extensions", "leaf")
        context = load(cert, key)
        # An interruption cannot leave an old manifest claiming a new certificate.
        manifest.unlink(missing_ok=True)
        if key != leaf_key:
            key.chmod(0o600)
            os.replace(key, leaf_key)
        os.replace(cert, leaf_cert)
        atomic_json(manifest, wanted)
        return context, ca_cert
