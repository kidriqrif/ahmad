"""What hands never touches, and what a request would do. Pure rules, no Windows calls, so they are all
testable. Sections 4 and 5 of spec/SPEC-ahmad-hands.md."""

from __future__ import annotations

import hashlib
import json
import re


class Refused(Exception):
    """Hands won't, or can't. `code` says which; the message is said to the owner."""

    def __init__(self, code: str, why: str):
        super().__init__(why)
        self.code = code


# Section 5: the owner's limits. Changing any of them is a change to the spec.
_MANAGERS = re.compile(
    r"\b(1password|bitwarden|keepass(xc)?|lastpass|dashlane|nordpass|proton ?pass|keeper|roboform|enpass)\b",
    re.I,
)
_PASSWORD_PAGES = re.compile(
    r"^\s*((chrome|edge|brave|opera|vivaldi)://(password-manager|wallet|settings/(passwords|autofill|payments))"
    r"|about:logins)",
    re.I,
)
_SECURITY_PROGRAMS = {
    "credentialuibroker.exe",
    "consent.exe",
    "logonui.exe",
    "lockapp.exe",
    "sechealthui.exe",
}
_SECURITY_TITLES = re.compile(r"^(windows security|credential manager|windows hello setup)$", re.I)
# The owner's third limit (2026-12-20): Chrome is the only browser Ahmad uses, so his own work stays apart
# from the owner's personal browsing. A window of any other browser is never read or touched.
_OTHER_BROWSERS = {
    "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "arc", "chromium", "waterfox", "librewolf",
}  # fmt: skip
# their Start menu shortcuts (whole names, so "Arc Studio" is not one) and the addresses that open them
_BROWSER_LINKS = re.compile(
    r"(microsoft edge( beta| dev| canary)?|(mozilla )?firefox( private browsing| developer edition| nightly)?"
    r"|brave( browser)?( beta| nightly)?|opera( gx)?( browser)?|vivaldi|internet explorer( \(64-bit\))?"
    r"|arc|chromium|waterfox|librewolf)\.lnk"
)
_BROWSER_SCHEMES = re.compile(
    r"\s*(microsoft-edge[a-z-]*|edge|firefox(url)?|brave|opera|vivaldi|chromium|arc|ie\.https?):", re.I
)
# command-line tools that hand out stored passwords
_VAULT_TOOLS = {"bw", "op", "keepassxc-cli", "lpass", "dcli", "cmdkey", "vaultcmd"}

KEYS_HIDDEN = "(holds keys, not shown)"  # what a window shows instead
# a line of a key file, as it shows in a file, a program's output or a window
SECRET_LINE = re.compile(
    # the look ahead and "++" never go back over the name, so a very long line costs no more than its length
    r"[\s\ufeff]*(?:export\s+)?(?=[A-Z0-9_]*?(?:KEY|TOKEN|SECRET|PASSWORD|PASS|PWD))[A-Z0-9_]++\s*=\s*\S"
)

# ---- what an action would do (section 4). A heuristic that errs towards "spend", not a guarantee. ----
_SEND = re.compile(r"\b(send|post|reply|share|publish)\b|发送|发布|回复|分享", re.I)
_SPEND = re.compile(
    r"\b(pay|buy|place (your )?order|order now|purchase|subscribe|confirm payment|check ?out|transfer|"
    r"send money|donate|start (your )?(free )?trial)\b|付款|支付|购买|订阅|转账|下单",
    re.I,
)
_PAYMENT_PLACE = re.compile(
    r"checkout|payment|billing|ibanking|(internet|online) banking|paypal\.com|stripe\.com|dbs\.com|"
    r"posb\.com|ocbc\.com|uob(group)?\.com",
    re.I,
)
_CARD_FIELD = re.compile(
    r"card number|(credit|debit) card|\bcvv\b|\bcvc\b|expiry|expiration|\biban\b|account number"
    r"|sort code|卡号",
    re.I,
)
# the owner's choice: tools that can start billed resources count as spending
_BILLING_TOOLS = {
    "az", "aws", "gcloud", "gsutil", "bq", "stripe", "paypal", "doctl", "heroku", "vercel", "netlify",
    "terraform", "pulumi", "flyctl", "fly", "railway", "wrangler", "oci", "ibmcloud", "supabase", "firebase",
}  # fmt: skip


# On the phone the app says it: in one that moves money nothing is pressed, whatever the button is called.
_MONEY_APPS = re.compile(
    r"^\S*(?:dbs|posb|ocbc|uob|bank|wallet|paylah|paynow|paypal|hsbc|alipay|\.scb\b|\.s?pay\b|\.nfc\.payment|revolut|"
    r"transferwise|youtrip|binance|coinbase|crypto)",
    re.I,
)
_PRICE = re.compile(
    r"\s*(?:buy |get )?(?:s?\$|sgd|usd|us\$|rm|€|£)\s?\d[\d.,]*\s*", re.I
)  # a button that is a price
_PHONE_VAULT = re.compile(
    r"onepassword|samsungpass|bitwarden|proton\.android\.pass|keepass|lastpass|dashlane|nordpass|protonpass",
    re.I,
)


def is_price(label: str) -> bool:
    return bool(_PRICE.fullmatch(label))


def typeable(text: str) -> str:
    """The text as it is typed on the phone: on one line, with the quotes that a keyboard has."""
    for curly, plain in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"')):
        text = text.replace(curly, plain)
    return " ".join(text.split())


def phone_vault(name: str) -> bool:
    return bool(_MANAGERS.search(name) or _PHONE_VAULT.search(name))


def file_name(path: str) -> str:
    return path.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def tool_name(path: str) -> str:
    """'C:\\...\\az.cmd' -> 'az'."""
    return re.sub(r"\.(exe|cmd|bat|ps1)$", "", file_name(path))


def password_manager(name: str) -> bool:
    return bool(_MANAGERS.search(name))


def never_touch(program: str = "", title: str = "", address: str = "") -> str | None:
    """Why hands keeps out of this, or None."""
    if _MANAGERS.search(file_name(program)) or _MANAGERS.search(title):
        return "that's a password manager"
    if _PASSWORD_PAGES.match(address):
        return "that's a saved passwords page"
    if file_name(program) in _SECURITY_PROGRAMS or _SECURITY_TITLES.match(title.strip()):
        return "that's a Windows security prompt"
    if (
        tool_name(program) in _OTHER_BROWSERS
        or _BROWSER_LINKS.fullmatch(file_name(program))
        or _BROWSER_SCHEMES.match(address)
    ):
        return "Chrome is the only browser I use"
    return None


def secret_container(role: str, name: str, value: str) -> bool:
    """A password manager's pop-up inside a browser window: nothing under it is read or touched."""
    if role not in ("pane", "window", "document", "group"):
        return False
    return bool(_MANAGERS.search(name)) or value.startswith(("chrome-extension://", "extension://"))


def vault_tool(program: str) -> bool:
    return tool_name(program) in _VAULT_TOOLS or bool(_MANAGERS.search(file_name(program)))


def classify(kind: str, *, name: str = "", place: str = "", program: str = "") -> str:
    """read | change | send | spend. `name` is the control, `place` its page, window and dialog."""
    if kind.startswith("see."):
        return "read"
    if kind == "act.shell":
        # `name` is the whole command line: a shell can start `az` or `aws` as an argument
        words = {tool_name(word) for word in re.split(r"[\s;&|()\"'`,]+", name.lower())}
        return "spend" if _BILLING_TOOLS & ({tool_name(program)} | words) else "change"
    if kind == "act.phone":  # sending there is the owner's to ask for (2026-12-30); paying is not
        paying = _PAYMENT_PLACE.search(place) or _MONEY_APPS.search(place)
        named = _SPEND.search(name) or _CARD_FIELD.search(name) or is_price(name)
        return "spend" if paying or named else "change"
    if kind in ("act.click", "act.type"):
        if _PAYMENT_PLACE.search(place) or (kind == "act.type" and _CARD_FIELD.search(name)):
            return "spend"
        if kind == "act.click":
            if _SPEND.search(name):
                return "spend"
            if _SEND.search(name):
                return "send"
    return "change"


def digest(kind: str, args: dict, identity: dict) -> str:
    """Ties a perform to what identify saw: a changed target gives a different digest."""
    canonical = json.dumps([kind, args, identity], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
