"""自签 HTTPS 证书（给手机端提供"安全上下文"）

为什么需要：浏览器只允许 HTTPS（或 localhost）页面调用麦克风/摄像头/屏幕唤醒锁。
手机通过 http://局域网IP 访问时 navigator.mediaDevices 为 undefined，手机麦/摄像头无法工作。
所以在主端口之外再开一个 HTTPS 端口（主端口+1），手机访问 https://IP:https端口/，
首次打开点"继续前往/访问此网站"接受自签证书即可。

证书按当前局域网 IP 生成 SAN；IP 变化时自动重签。
"""
import datetime
import ipaddress
import json
import logging
import os
import ssl
import subprocess
import sys

from server.paths import DATA_DIR

log = logging.getLogger("deeplink.certs")

CERT_DIR = DATA_DIR / "cert"
CERT_FILE = CERT_DIR / "deeplink.crt"
KEY_FILE = CERT_DIR / "deeplink.key"
META_FILE = CERT_DIR / "san.json"


def _san_names(ips):
    """要写进证书 SAN 的名字：localhost + 127.0.0.1 + 所有局域网 IP（去重保序）"""
    wanted = ["localhost", "127.0.0.1"]
    for ip in ips or []:
        try:
            ipaddress.ip_address(str(ip))
        except ValueError:
            continue
        if str(ip) not in wanted:
            wanted.append(str(ip))
    return wanted


def ensure_cert(ips):
    """确保证书存在且覆盖当前全部 LAN IP；返回 (cert_path, key_path)"""
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    wanted = _san_names(ips)
    if CERT_FILE.exists() and KEY_FILE.exists():
        try:
            meta = json.loads(META_FILE.read_text(encoding="utf-8"))
            if set(wanted) <= set(meta.get("sans", [])):
                return CERT_FILE, KEY_FILE
        except Exception:
            pass  # 元数据损坏 → 重签

    # 只有确实需要新证书时才加载 cryptography（常见启动走上面的缓存分支）。
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DeepLink")])
    now = datetime.datetime.now(datetime.timezone.utc)
    sans = []
    for n in wanted:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            sans.append(x509.DNSName(n))
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    KEY_FILE.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption()))
    CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    META_FILE.write_text(json.dumps({"sans": wanted}, ensure_ascii=False), encoding="utf-8")
    log.info("已生成自签 HTTPS 证书 (SAN: %s)", ", ".join(wanted))
    return CERT_FILE, KEY_FILE


def _cert_current(wanted):
    """证书与元数据是否已覆盖 wanted（不加载 cryptography）"""
    if not (CERT_FILE.exists() and KEY_FILE.exists()):
        return False
    try:
        meta = json.loads(META_FILE.read_text(encoding="utf-8"))
        return set(wanted) <= set(meta.get("sans", []))
    except Exception:
        return False


def _cert_worker_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--cert-worker"]
    main_py = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    return [sys.executable, main_py, "--cert-worker"]


def _generate_cert_in_subprocess(ips):
    """在短命子进程里签发证书，避免主进程常驻加载 cryptography（约 15MB）。"""
    env = os.environ.copy()
    env["DEEPLINK_CERT_IPS"] = json.dumps(list(ips or []), ensure_ascii=False)
    subprocess.run(
        _cert_worker_command(), env=env, cwd=str(DATA_DIR.parent),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=True)


def run_cert_worker():
    """--cert-worker 入口：生成/续签自签证书，成功后退出。"""
    try:
        ips = json.loads(os.environ.get("DEEPLINK_CERT_IPS") or "[]")
    except Exception:
        ips = []
    ensure_cert(ips)
    return 0


def ensure_ssl_context(ips):
    """返回可用的 SSLContext（证书缺失/IP 变化时自动重签）"""
    wanted = _san_names(ips)
    if not _cert_current(wanted):
        try:
            _generate_cert_in_subprocess(ips)
        except Exception as e:  # 子进程失败则退回进程内签发，不丢 HTTPS
            log.warning("子进程签发证书失败，改为进程内签发: %s", e)
            ensure_cert(ips)
    cert, key = ensure_cert(ips)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    return ctx
