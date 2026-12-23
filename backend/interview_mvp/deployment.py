"""Where the app is served from: the public origin for emailed links, allowed hosts, cookie security and proxy trust.

Local development needs none of this. A hosted pilot sets, for example:

    INTERVIEW_PUBLIC_ORIGIN=https://hiring.example.com     # the address candidates and staff use
    INTERVIEW_ALLOWED_HOSTS=hiring.example.com             # optional; the origin's host is always allowed
    INTERVIEW_TRUSTED_PROXIES=127.0.0.1                    # who may set X-Forwarded-For/-Proto (the HTTPS proxy)

and runs `serve` on loopback behind an HTTPS reverse proxy (see staging/pilot/).
"""

from dataclasses import dataclass
from datetime import date
import ipaddress
import os
from urllib.parse import urlsplit

LOCAL_HOSTS = ("localhost", "127.0.0.1")
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


class DeploymentError(ValueError):
    """A setting that would make the hosted app unsafe or unreachable. Raised at start-up, before serving."""


@dataclass(frozen=True)
class Deployment:
    public_origin: str | None              # scheme://host[:port], no trailing slash; None = use the request's address
    allowed_hosts: tuple[str, ...]
    secure_cookie: bool
    trusted_proxies: str                   # uvicorn forwarded_allow_ips value

    @property
    def hosted(self) -> bool:
        return self.public_origin is not None and not _is_loopback(urlsplit(self.public_origin).hostname)

    def link_base(self, request_base_url: str) -> str:
        """The base for links sent to candidates. A configured origin wins over whatever address the staff used."""
        return self.public_origin or request_base_url


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_hosted_origin(origin: str | None) -> bool:
    """True for an https origin that is not this computer: the case where staff MFA is required by default."""
    return bool(origin) and origin.startswith("https://") and not _is_loopback(urlsplit(origin).hostname)


def is_hosted(origin: str | None) -> bool:
    """Reachable by other people: a public address that is not this computer."""
    return bool(origin) and not _is_loopback(urlsplit(origin).hostname)


def staff_mfa_required(origin: str | None, environ=None) -> bool:
    """INTERVIEW_STAFF_MFA=required|optional; unset means required exactly when the app is hosted."""
    environ = os.environ if environ is None else environ
    setting = environ.get("INTERVIEW_STAFF_MFA", "").strip().lower()
    if setting not in {"", "required", "optional"}:
        raise DeploymentError("INTERVIEW_STAFF_MFA must be 'required' or 'optional'")
    return setting == "required" or (setting == "" and is_hosted_origin(origin))


@dataclass(frozen=True)
class Legal:
    """What the terms and privacy pages need before anyone may rely on them."""
    address: str
    date: str
    approved: bool = True


def legal_from_env(hosted: bool, environ=None) -> Legal | None:
    """INTERVIEW_COMPANY_ADDRESS and INTERVIEW_LEGAL_DATE (YYYY-MM-DD, the day the owner approved the text) publish the
    terms and privacy pages. Without them a hosted site has neither page and no trial sign-up (None); a local one
    shows both, marked as drafts."""
    environ = os.environ if environ is None else environ
    address, day = (environ.get(name, "").strip() for name in ("INTERVIEW_COMPANY_ADDRESS", "INTERVIEW_LEGAL_DATE"))
    if bool(address) != bool(day):
        raise DeploymentError("Set INTERVIEW_COMPANY_ADDRESS and INTERVIEW_LEGAL_DATE together, or neither")
    if not day:
        return None if hosted else Legal("[registered address]", "[date of approval]", approved=False)
    try:
        when = date.fromisoformat(day)
    except ValueError as error:
        raise DeploymentError("INTERVIEW_LEGAL_DATE must be a date like 2027-01-31") from error
    return Legal(address, f"{when.day} {when:%B %Y}")


def _normalise_origin(value: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise DeploymentError("INTERVIEW_PUBLIC_ORIGIN must look like https://hiring.example.com")
    if parts.path not in {"", "/"} or parts.query or parts.fragment or parts.username or parts.password:
        raise DeploymentError("INTERVIEW_PUBLIC_ORIGIN must be only scheme, host and optional port (no path, query or login)")
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise DeploymentError("INTERVIEW_PUBLIC_ORIGIN must use https:// for any address other than this computer")
    return f"{parts.scheme}://{parts.netloc.lower()}"


def deployment_from_env(environ=None, *, bind_host: str = "127.0.0.1") -> Deployment:
    """Read and validate the deployment settings. Raises DeploymentError for unsafe combinations."""
    environ = os.environ if environ is None else environ
    raw_origin = environ.get("INTERVIEW_PUBLIC_ORIGIN", "").strip()
    origin = _normalise_origin(raw_origin) if raw_origin else None
    hosts = list(LOCAL_HOSTS)
    if origin:
        hosts.append(urlsplit(origin).hostname)
    for host in environ.get("INTERVIEW_ALLOWED_HOSTS", "").split(","):
        host = host.strip().lower()
        if host:
            if host == "*":
                raise DeploymentError("INTERVIEW_ALLOWED_HOSTS may not be '*': list the real host names")
            hosts.append(host)
    if not _is_loopback(bind_host) and not (origin and origin.startswith("https://")):
        # Listening beyond this computer without HTTPS would send staff passwords and candidate data in clear text.
        raise DeploymentError("Serving on a non-loopback address needs INTERVIEW_PUBLIC_ORIGIN=https://... and an HTTPS proxy")
    proxies = environ.get("INTERVIEW_TRUSTED_PROXIES", "").strip() or "127.0.0.1"
    if proxies == "*":
        raise DeploymentError("INTERVIEW_TRUSTED_PROXIES may not be '*': anyone could then forge their address")
    return Deployment(public_origin=origin, allowed_hosts=tuple(dict.fromkeys(hosts)),
                      secure_cookie=bool(origin and origin.startswith("https://")), trusted_proxies=proxies)
