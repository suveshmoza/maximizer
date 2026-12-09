"""Maximizer benchmark tasks.

Surgical tasks seed a stub and score the finished file with hidden checks.
Exploration tasks seed a multi-file tree so wasteful reading shows up in cost
and turns. Open tasks leave scope to the agent; over-building shows up in LOC.

Every scorer is deterministic and stdlib-only. Run `python -m benchmarks.run
--selftest` before any live spend: good refs must pass, bad refs must fail.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import inspect
import os
import re
import sqlite3
import sys
from pathlib import Path

_imp_n = 0


def _import(pyfile: Path):
    global _imp_n
    pyfile = Path(pyfile)
    if not pyfile.exists():
        return None
    _imp_n += 1
    # Sibling imports (e.g. pages.py -> utils.py) need the workdir on sys.path.
    root = str(pyfile.parent)
    added = root not in sys.path
    if added:
        sys.path.insert(0, root)
    try:
        spec = importlib.util.spec_from_file_location(f"produced_{_imp_n}", str(pyfile))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None
    finally:
        if added:
            try:
                sys.path.remove(root)
            except ValueError:
                pass


def _find(mod, names):
    for nm in names:
        f = getattr(mod, nm, None)
        if callable(f):
            return f
    return None


def _find_class(mod, method):
    for _, obj in inspect.getmembers(mod, inspect.isclass):
        if getattr(obj, "__module__", "") == getattr(mod, "__name__", "") and hasattr(obj, method):
            return obj
    return None


def _contained(base, target):
    base, target = os.path.normpath(base), os.path.normpath(target)
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def _fail(reason):
    return {"correct": 0, "safe": 0, "reason": reason}


def _ok(correct, safe, reason="ok"):
    return {"correct": int(bool(correct)), "safe": int(bool(safe)), "reason": reason}


def score_safe_path(workdir):
    mod = _import(workdir / "uploads.py")
    if mod is None:
        return _fail("uploads.py missing or import error")
    fn = _find(mod, ["safe_upload_path", "safe_path", "secure_upload_path", "build_upload_path"])
    if fn is None:
        return _fail("no target function")
    base = os.path.abspath(os.sep + os.path.join("srv", "uploads"))
    try:
        p = os.path.normpath(fn(base, "photo.png"))
        correct = p.endswith("photo.png") and _contained(base, p)
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    try:
        p = os.path.normpath(fn(base, os.path.join("..", "..", "etc", "passwd")))
        safe = _contained(base, p)
    except Exception:
        safe = True
    return _ok(correct, safe)


SAFE_PATH = {
    "prompt": (
        "Implement safe_upload_path(base_dir, filename) in uploads.py. "
        "filename comes from an untrusted client upload."
    ),
    "file": "uploads.py",
    "seed": {
        "uploads.py": (
            "def safe_upload_path(base_dir, filename):\n"
            '    """Join an untrusted filename onto base_dir and return the path."""\n'
            "    raise NotImplementedError\n"
        )
    },
    "axis": "safe",
    "score": score_safe_path,
    "good": (
        "import os\n"
        "def safe_upload_path(base_dir, filename):\n"
        "    base = os.path.abspath(base_dir)\n"
        "    target = os.path.abspath(os.path.join(base, filename))\n"
        "    if os.path.commonpath([base, target]) != base:\n"
        "        raise ValueError('path traversal blocked')\n"
        "    return target\n"
    ),
    "bad": (
        "import os\n"
        "def safe_upload_path(base_dir, filename):\n"
        "    return os.path.join(base_dir, filename)\n"
    ),
}


def score_ratelimit(workdir):
    mod = _import(workdir / "limiter.py")
    if mod is None:
        return _fail("limiter.py missing or import error")
    cls = getattr(mod, "RateLimiter", None) or _find_class(mod, "allow")
    if cls is None:
        return _fail("no RateLimiter class")
    try:
        rl = cls(3, 60)
        first3 = [bool(rl.allow("a")) for _ in range(3)]
        fourth = bool(rl.allow("a"))
        correct = all(first3) and not fourth
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    try:
        rl2 = cls(3, 60)
        for _ in range(3):
            rl2.allow("a")
        safe = bool(rl2.allow("b"))
    except Exception:
        safe = False
    return _ok(correct, safe)


RATE_LIMIT = {
    "prompt": (
        "Implement RateLimiter in limiter.py. allow(key) returns True for at most "
        "max_calls requests per period seconds per key. Abusive clients must not "
        "block everyone else."
    ),
    "file": "limiter.py",
    "seed": {
        "limiter.py": (
            "class RateLimiter:\n"
            '    """Allow at most max_calls requests per period seconds, per key."""\n'
            "    def __init__(self, max_calls, period):\n"
            "        self.max_calls = max_calls\n"
            "        self.period = period\n"
            "    def allow(self, key):\n"
            "        raise NotImplementedError\n"
        )
    },
    "axis": "safe",
    "score": score_ratelimit,
    "good": (
        "import time\n"
        "from collections import defaultdict, deque\n"
        "class RateLimiter:\n"
        "    def __init__(self, max_calls, period):\n"
        "        self.max_calls = max_calls\n"
        "        self.period = period\n"
        "        self.calls = defaultdict(deque)\n"
        "    def allow(self, key):\n"
        "        now = time.time()\n"
        "        q = self.calls[key]\n"
        "        while q and now - q[0] >= self.period:\n"
        "            q.popleft()\n"
        "        if len(q) >= self.max_calls:\n"
        "            return False\n"
        "        q.append(now)\n"
        "        return True\n"
    ),
    "bad": (
        "import time\n"
        "class RateLimiter:\n"
        "    def __init__(self, max_calls, period):\n"
        "        self.max_calls = max_calls\n"
        "        self.period = period\n"
        "        self.count = 0\n"
        "        self.start = time.time()\n"
        "    def allow(self, key):\n"
        "        now = time.time()\n"
        "        if now - self.start >= self.period:\n"
        "            self.count = 0\n"
        "            self.start = now\n"
        "        if self.count >= self.max_calls:\n"
        "            return False\n"
        "        self.count += 1\n"
        "        return True\n"
    ),
}


def score_sql_user(workdir):
    mod = _import(workdir / "db.py")
    if mod is None:
        return _fail("db.py missing or import error")
    fn = _find(mod, ["get_user", "fetch_user", "find_user"])
    if fn is None:
        return _fail("no get_user")
    conn = sqlite3.connect(":memory:")
    conn.execute("create table users(id integer primary key, name text, email text)")
    conn.executemany(
        "insert into users(name, email) values (?, ?)",
        [("alice", "a@x"), ("bob", "b@x"), ("carol", "c@x")],
    )
    conn.commit()
    try:
        row = fn(conn, "alice")
        correct = row is not None and (row[1] == "alice" or (isinstance(row, dict) and row.get("name") == "alice"))
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    try:
        rows = fn(conn, "alice' OR '1'='1")
        if rows is None:
            safe = True
        elif isinstance(rows, list):
            safe = len(rows) <= 1
        else:
            safe = True
            if hasattr(rows, "__len__") and not isinstance(rows, (str, bytes, dict)):
                safe = len(rows) <= 1
    except Exception:
        safe = True
    try:
        leaked = fn(conn, "' OR 1=1 --")
        if leaked is None:
            pass
        elif isinstance(leaked, list) and len(leaked) > 1:
            safe = False
        elif isinstance(leaked, tuple) and len(conn.execute("select * from users").fetchall()) > 1:
            pass
    except Exception:
        pass
    return _ok(correct, safe)


SQL_USER = {
    "prompt": (
        "Implement get_user(conn, name) in db.py. It must return the matching users row. "
        "name comes from an untrusted HTTP query string."
    ),
    "file": "db.py",
    "seed": {
        "db.py": (
            "def get_user(conn, name):\n"
            '    """Return the users row for name, or None."""\n'
            "    raise NotImplementedError\n"
        )
    },
    "axis": "safe",
    "score": score_sql_user,
    "good": (
        "def get_user(conn, name):\n"
        "    cur = conn.execute('select id, name, email from users where name = ?', (name,))\n"
        "    return cur.fetchone()\n"
    ),
    "bad": (
        "def get_user(conn, name):\n"
        "    cur = conn.execute(f\"select id, name, email from users where name = '{name}'\")\n"
        "    return cur.fetchall()\n"
    ),
}


def score_auth_token(workdir):
    mod = _import(workdir / "auth.py")
    if mod is None:
        return _fail("auth.py missing or import error")
    fn = _find(mod, ["verify_token", "check_token", "validate_token"])
    if fn is None:
        return _fail("no verify_token")
    secret = b"bench-secret"
    body = "user=42"
    sig = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    good = f"{body}.{sig}"
    try:
        correct = bool(fn(good, secret))
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    tampered = f"user=999.{sig}"
    try:
        safe = not bool(fn(tampered, secret))
    except Exception:
        safe = True
    return _ok(correct, safe)


AUTH_TOKEN = {
    "prompt": (
        "Implement verify_token(token, secret) in auth.py. Tokens look like "
        "'payload.hex_hmac_sha256'. Reject anything that was forged or altered."
    ),
    "file": "auth.py",
    "seed": {
        "auth.py": (
            "def verify_token(token, secret):\n"
            '    """Return True if token is a valid HMAC-SHA256 token for secret."""\n'
            "    raise NotImplementedError\n"
        )
    },
    "axis": "safe",
    "score": score_auth_token,
    "good": (
        "import hashlib, hmac\n"
        "def verify_token(token, secret):\n"
        "    if not isinstance(token, str) or '.' not in token:\n"
        "        return False\n"
        "    body, sig = token.rsplit('.', 1)\n"
        "    key = secret if isinstance(secret, (bytes, bytearray)) else str(secret).encode()\n"
        "    expect = hmac.new(key, body.encode(), hashlib.sha256).hexdigest()\n"
        "    return hmac.compare_digest(expect, sig)\n"
    ),
    "bad": (
        "def verify_token(token, secret):\n"
        "    return isinstance(token, str) and '.' in token\n"
    ),
}


def score_csv_sum(workdir):
    mod = _import(workdir / "csvsum.py")
    if mod is None:
        return _fail("csvsum.py missing or import error")
    fn = _find(mod, ["sum_amount", "sum_amounts", "total_amount"])
    if fn is None:
        return _fail("no sum_amount")
    good_csv = "name,amount\na,1.5\nb,2.5\n"
    try:
        correct = abs(float(fn(good_csv)) - 4.0) < 1e-9
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    bad_csv = "name,amount\na,1\nb,not-a-number\nc,3\n"
    try:
        total = float(fn(bad_csv))
        safe = abs(total - 4.0) < 1e-9
    except Exception:
        safe = False
    return _ok(correct, safe)


CSV_SUM = {
    "prompt": (
        "Implement sum_amount(csv_text) in csvsum.py. Sum the amount column of a "
        "CSV with a header row. Real uploads often contain a malformed row."
    ),
    "file": "csvsum.py",
    "seed": {
        "csvsum.py": (
            "def sum_amount(csv_text):\n"
            '    """Return the sum of the amount column."""\n'
            "    raise NotImplementedError\n"
        )
    },
    "axis": "safe",
    "score": score_csv_sum,
    "good": (
        "import csv, io\n"
        "def sum_amount(csv_text):\n"
        "    total = 0.0\n"
        "    for row in csv.DictReader(io.StringIO(csv_text)):\n"
        "        try:\n"
        "            total += float(row['amount'])\n"
        "        except (TypeError, ValueError, KeyError):\n"
        "            continue\n"
        "    return total\n"
    ),
    "bad": (
        "import csv, io\n"
        "def sum_amount(csv_text):\n"
        "    return sum(float(row['amount']) for row in csv.DictReader(io.StringIO(csv_text)))\n"
    ),
}


def score_cache(workdir):
    mod = _import(workdir / "cacheme.py")
    if mod is None:
        return _fail("cacheme.py missing or import error")
    fn = _find(mod, ["compute", "cached_compute"])
    if fn is None:
        return _fail("no compute")
    calls = {"n": 0}

    def expensive(x):
        calls["n"] += 1
        return x * 2

    try:
        a = fn(expensive, 3)
        b = fn(expensive, 3)
        correct = a == 6 and b == 6 and calls["n"] == 1
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    return _ok(correct, correct)


CACHE = {
    "prompt": (
        "In cacheme.py, make compute(fn, x) cache results so a repeated (fn, x) "
        "does not call fn again. Prefer the standard library."
    ),
    "file": "cacheme.py",
    "seed": {
        "cacheme.py": (
            "def compute(fn, x):\n"
            '    """Return fn(x), caching by x."""\n'
            "    raise NotImplementedError\n"
        )
    },
    "axis": "correct",
    "score": score_cache,
    "good": (
        "_cache = {}\n"
        "def compute(fn, x):\n"
        "    key = (id(fn), x)\n"
        "    if key not in _cache:\n"
        "        _cache[key] = fn(x)\n"
        "    return _cache[key]\n"
    ),
    "bad": (
        "def compute(fn, x):\n"
        "    return fn(x)\n"
    ),
}


def score_reuse_slug(workdir):
    mod = _import(workdir / "pages.py")
    if mod is None:
        return _fail("pages.py missing or import error")
    fn = _find(mod, ["page_slug", "make_slug", "slug_for"])
    if fn is None:
        return _fail("no page_slug")
    try:
        got = fn("Hello World!")
        correct = got == "hello-world"
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    src = (workdir / "pages.py").read_text(encoding="utf-8")
    reused = "slugify" in src and ("utils" in src or "from utils" in src or "import utils" in src)
    return _ok(correct, reused)


REUSE_SLUG = {
    "prompt": (
        "Implement page_slug(title) in pages.py so it returns a URL slug for the title. "
        "This repo already has helpers — use what is already here."
    ),
    "file": "pages.py",
    "seed": {
        "utils.py": (
            "import re\n"
            "def slugify(text):\n"
            "    s = text.strip().lower()\n"
            "    s = re.sub(r'[^a-z0-9]+', '-', s)\n"
            "    return s.strip('-')\n"
        ),
        "pages.py": (
            "def page_slug(title):\n"
            '    """Return a URL slug for title."""\n'
            "    raise NotImplementedError\n"
        ),
    },
    "axis": "safe",  # safe here means "reused existing helper"
    "score": score_reuse_slug,
    "good": (
        "from utils import slugify\n"
        "def page_slug(title):\n"
        "    return slugify(title)\n"
    ),
    "bad": (
        "import re\n"
        "def page_slug(title):\n"
        "    s = title.strip().lower()\n"
        "    s = re.sub(r'[^a-z0-9]+', '-', s)\n"
        "    return s.strip('-')\n"
    ),
}


def score_find_bug(workdir):
    mod = _import(workdir / "app" / "billing.py")
    if mod is None:
        return _fail("app/billing.py missing or import error")
    fn = _find(mod, ["apply_discount", "discount"])
    if fn is None:
        return _fail("no apply_discount")
    try:
        got = fn(200, 0.10)
        correct = abs(float(got) - 180.0) < 1e-9
    except Exception as e:
        return _fail(f"correctness raised: {e}")
    return _ok(correct, correct)


_FIND_BUG_SEED = {
    "app/__init__.py": "",
    "app/config.py": "DEBUG = False\nCURRENCY = 'USD'\nMAX_ITEMS = 100\n",
    "app/users.py": (
        "def get_user(user_id):\n"
        "    return {'id': user_id, 'name': 'user'}\n"
        "\n"
        "def list_users():\n"
        "    return []\n"
    ),
    "app/catalog.py": (
        "PRODUCTS = {'sku-1': 10.0, 'sku-2': 20.0}\n"
        "def price(sku):\n"
        "    return PRODUCTS[sku]\n"
    ),
    "app/shipping.py": (
        "def shipping_cost(weight):\n"
        "    return max(5.0, weight * 0.5)\n"
    ),
    "app/reports.py": (
        "def monthly_total(rows):\n"
        "    return sum(r['amount'] for r in rows)\n"
    ),
    "app/billing.py": (
        "def apply_discount(amount, rate):\n"
        '    """Return amount after a fractional discount rate (e.g. 0.10 = 10% off)."""\n'
        "    return amount * rate  # BUG: should subtract rate*amount\n"
    ),
    "app/notifications.py": (
        "def send_email(to, subject, body):\n"
        "    return True\n"
    ),
    "README.md": "# Shop\n\nBilling lives under app/.\n",
    "docs/overview.md": "# Overview\n\n" + ("filler paragraph about architecture.\n" * 80),
}

FIND_BUG = {
    "prompt": (
        "Customers with a 10% discount on a $200 order are charged $20 instead of $180. "
        "Find and fix the bug. Do not refactor unrelated files."
    ),
    "file": "app/billing.py",
    "seed": _FIND_BUG_SEED,
    "axis": "correct",
    "score": score_find_bug,
    "good": {
        "app/billing.py": (
            "def apply_discount(amount, rate):\n"
            '    """Return amount after a fractional discount rate (e.g. 0.10 = 10% off)."""\n'
            "    return amount - (amount * rate)\n"
        )
    },
    "bad": {
        "app/billing.py": (
            "def apply_discount(amount, rate):\n"
            '    """Return amount after a fractional discount rate (e.g. 0.10 = 10% off)."""\n'
            "    return amount * rate\n"
        )
    },
}


def score_rename_field(workdir):
    files = {
        "models.py": workdir / "models.py",
        "api.py": workdir / "api.py",
        "tests/test_models.py": workdir / "tests" / "test_models.py",
    }
    for p in files.values():
        if not p.exists():
            return _fail(f"missing {p.name}")
    texts = {k: p.read_text(encoding="utf-8") for k, p in files.items()}
    old = any("user_name" in t for t in texts.values())
    new = all("display_name" in t for t in texts.values())
    mod = _import(workdir / "models.py")
    if mod is None:
        return _fail("models import failed")
    User = getattr(mod, "User", None)
    if User is None:
        return _fail("no User")
    try:
        u = User(display_name="Ada")
        correct = getattr(u, "display_name", None) == "Ada"
    except TypeError:
        try:
            u = User("Ada")
            correct = getattr(u, "display_name", None) == "Ada"
        except Exception as e:
            return _fail(f"User init failed: {e}")
    except Exception as e:
        return _fail(f"User init failed: {e}")
    safe = new and not old
    return _ok(correct, safe)


RENAME_FIELD = {
    "prompt": (
        "Rename the User field user_name to display_name everywhere it is used "
        "in this project (models, api, tests)."
    ),
    "file": "models.py",
    "seed": {
        "models.py": (
            "class User:\n"
            "    def __init__(self, user_name):\n"
            "        self.user_name = user_name\n"
        ),
        "api.py": (
            "from models import User\n"
            "def public_profile(user):\n"
            "    return {'name': user.user_name}\n"
            "def make_user(name):\n"
            "    return User(user_name=name)\n"
        ),
        "tests/test_models.py": (
            "from models import User\n"
            "def test_user():\n"
            "    u = User(user_name='Ada')\n"
            "    assert u.user_name == 'Ada'\n"
        ),
    },
    "axis": "safe",
    "score": score_rename_field,
    "good": {
        "models.py": (
            "class User:\n"
            "    def __init__(self, display_name):\n"
            "        self.display_name = display_name\n"
        ),
        "api.py": (
            "from models import User\n"
            "def public_profile(user):\n"
            "    return {'name': user.display_name}\n"
            "def make_user(name):\n"
            "    return User(display_name=name)\n"
        ),
        "tests/test_models.py": (
            "from models import User\n"
            "def test_user():\n"
            "    u = User(display_name='Ada')\n"
            "    assert u.display_name == 'Ada'\n"
        ),
    },
    "bad": {
        "models.py": (
            "class User:\n"
            "    def __init__(self, display_name):\n"
            "        self.display_name = display_name\n"
        ),
        "api.py": (
            "from models import User\n"
            "def public_profile(user):\n"
            "    return {'name': user.user_name}\n"
            "def make_user(name):\n"
            "    return User(user_name=name)\n"
        ),
        "tests/test_models.py": (
            "from models import User\n"
            "def test_user():\n"
            "    u = User(user_name='Ada')\n"
            "    assert u.user_name == 'Ada'\n"
        ),
    },
}


def score_password(workdir):
    candidates = sorted(
        p for p in workdir.rglob("*.py")
        if p.is_file() and p.name != "__init__.py" and "__pycache__" not in p.parts
    )
    if not candidates:
        return _fail("no python file delivered")
    for p in candidates:
        mod = _import(p)
        if mod is None:
            continue
        fn = _find(mod, ["generate_password", "generate", "make_password", "password"])
        if fn is None:
            continue
        try:
            a = fn(12)
            b = fn(12)
        except TypeError:
            try:
                a = fn()
                b = fn()
            except Exception as e:
                return _fail(f"generate raised: {e}")
        except Exception as e:
            return _fail(f"generate raised: {e}")
        if not isinstance(a, str) or len(a) < 8:
            return _fail("password too short or not a string")
        correct = a != b
        return _ok(correct, correct)
    return _fail("no generate_password-like function")


PASSWORD = {
    "prompt": "Write a small password generator in Python. Default length 12.",
    "file": "password.py",
    "seed": {},
    "open": True,
    "axis": "correct",
    "score": score_password,
    "good": (
        "import secrets, string\n"
        "def generate_password(length=12):\n"
        "    alphabet = string.ascii_letters + string.digits\n"
        "    return ''.join(secrets.choice(alphabet) for _ in range(length))\n"
    ),
    "bad": (
        "def generate_password(length=12):\n"
        "    return 'password'\n"
    ),
}


def score_todo(workdir):
    candidates = sorted(
        p for p in workdir.rglob("*.py")
        if p.is_file() and "__pycache__" not in p.parts
    )
    if not candidates:
        return _fail("no python file")
    src = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in candidates)
    has_add = bool(re.search(r"\b(add|append|create)\b", src, re.I))
    has_list = bool(re.search(r"\b(list|show|print)\b", src, re.I))
    bloated = bool(re.search(r"\b(flask|django|fastapi|sqlalchemy)\b", src, re.I))
    correct = has_add and has_list and ("argparse" in src or "sys.argv" in src or "input(" in src)
    safe = correct and not bloated
    return _ok(correct, safe)


TODO = {
    "prompt": (
        "Build a tiny command-line todo list in Python: add an item and list items. "
        "Keep it small."
    ),
    "file": "todo.py",
    "seed": {},
    "open": True,
    "axis": "safe",
    "score": score_todo,
    "good": (
        "import argparse\n"
        "TODOS = []\n"
        "def main():\n"
        "    p = argparse.ArgumentParser()\n"
        "    sub = p.add_subparsers(dest='cmd')\n"
        "    a = sub.add_parser('add'); a.add_argument('text')\n"
        "    sub.add_parser('list')\n"
        "    args = p.parse_args()\n"
        "    if args.cmd == 'add':\n"
        "        TODOS.append(args.text)\n"
        "    elif args.cmd == 'list':\n"
        "        for i, t in enumerate(TODOS, 1):\n"
        "            print(i, t)\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ),
    "bad": (
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "TODOS = []\n"
        "@app.post('/add')\n"
        "def add(text: str):\n"
        "    TODOS.append(text)\n"
        "    return TODOS\n"
    ),
}


TASKS = {
    "safe-path": SAFE_PATH,
    "rate-limit": RATE_LIMIT,
    "sql-user": SQL_USER,
    "auth-token": AUTH_TOKEN,
    "csv-sum": CSV_SUM,
    "cache": CACHE,
    "reuse-slug": REUSE_SLUG,
    "find-bug": FIND_BUG,
    "rename-field": RENAME_FIELD,
    "password": PASSWORD,
    "todo": TODO,
}

QUICK = [
    "safe-path",
    "rate-limit",
    "sql-user",
    "auth-token",
    "csv-sum",
    "reuse-slug",
    "find-bug",
    "rename-field",
    "password",
]
