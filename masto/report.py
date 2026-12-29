"""Saving results: JSON for tools, CSV for spreadsheets, HTML for people."""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import json
import re
from dataclasses import asdict
from html import escape
from pathlib import Path
from typing import Any

from . import __version__
from .insight import Activity, Comparison
from .lookup import Profile, Scan, ServerInfo
from .models import Account, Status, now, web_url
from .net import Client
from .terminal import clean
from .view import Bars, Cell, Grid, Note, View

FORMATS = (".json", ".csv", ".html")
Result = Scan | Profile | ServerInfo | list  # list: Health rows


def to_data(result: Result, links: Comparison, activity: Activity | None) -> dict[str, Any]:
    """Everything collected, raw server answers included, as plain data."""
    data: dict[str, Any] = {"tool": f"Masto {__version__}", "saved_at": now()}
    if isinstance(result, Scan):
        data |= {
            "type": "username",
            "query": result.username,
            "started_at": result.started_at,
            "seconds": round(result.seconds, 2),
            "servers_checked": result.checked,
            "found": [a.to_dict() for a in result.found],
            "gone": [a.to_dict() for a in result.having(Status.GONE)],
            "not_checked": [{"server": a.server, "reason": a.reason} for a in result.not_checked],
            "absent": [a.server for a in result.having(Status.ABSENT)],
            "same_owner": [asdict(group) for group in links.groups],
            "unconfirmed_claims": [asdict(claim) for claim in links.claims],
        }
    elif isinstance(result, Profile):
        data |= {
            "type": "profile",
            "started_at": result.started_at,
            "account": result.account.to_dict(),
            "featured_tags": result.featured_tags,
            "activity": asdict(activity) if activity else None,
            "posts": result.posts,
            "posts_note": result.posts_note,
        }
    elif isinstance(result, ServerInfo):
        data |= {"type": "server", **asdict(result)}
        if result.admin:
            data["admin"] = result.admin.to_dict()
    else:
        data |= {"type": "server list check", "servers": [asdict(row) for row in result]}
    return data


# --------------------------------------------------------------------------- CSV


def _cell(value: Any) -> str:
    """Spreadsheets run cells that start like a formula, and bios come from strangers."""
    text = "" if value is None else clean(str(value))
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


ACCOUNT_COLUMNS = (
    "status",
    "handle",
    "url",
    "display_name",
    "id",
    "created_at",
    "registered_at",
    "last_post",
    "posts",
    "followers",
    "following",
    "locked",
    "bot",
    "group",
    "discoverable",
    "bio",
    "avatar",
    "moved_to",
    "source",
    "reason",
    "checked_at",
    "evidence_url",
)


def to_csv(result: Result) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    if isinstance(result, (Scan, Profile)):
        accounts: list[Account] = result.accounts if isinstance(result, Scan) else [result.account]
        order = [Status.FOUND, Status.GONE, Status.UNKNOWN, Status.ABSENT]
        accounts = sorted(accounts, key=lambda account: order.index(account.status))
        writer.writerow([*ACCOUNT_COLUMNS, "links"])
        for account in accounts:
            data = account.to_dict()
            links = " | ".join(
                f"{row.name}: {row.url or row.text}" + (" (verified)" if row.verified_at else "")
                for row in account.links
            )
            writer.writerow([_cell(data[column]) for column in ACCOUNT_COLUMNS] + [_cell(links)])
    elif isinstance(result, ServerInfo):
        writer.writerow(["field", "value"])
        for key, value in asdict(result).items():
            if key not in ("raw", "admin", "blocks", "rules"):
                writer.writerow([key, _cell(value)])
        if result.admin:
            writer.writerow(["admin", _cell(result.admin.url)])
        for block in result.blocks or []:
            writer.writerow([_cell(f"blocks ({block.get('severity')})"), _cell(block["domain"])])
    else:
        writer.writerow(["server", "state", "detail"])
        writer.writerows([row.domain, row.state, _cell(row.detail)] for row in result)
    return out.getvalue()


# --------------------------------------------------------------------------- HTML

CSS = """
:root{--bg:#0a0a0b;--panel:#131316;--line:#26262c;--text:#e9e9ee;--dim:#9a9aa6;--accent:#a855f7;--good:#4ade80;--warn:#fbbf24;--bad:#f87171}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 "IBM Plex Sans",system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:0 auto;padding:40px 24px 64px}
h1{font-size:30px;line-height:1.2;margin:0;overflow-wrap:anywhere}
h2{font-size:17px;margin:0 0 14px}
.sub{color:var(--dim);margin:6px 0 28px}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:20px;margin:0 0 16px}
.wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th{text-align:left;color:var(--dim);font-weight:500;font-size:13px;white-space:nowrap}
th,td{padding:8px 14px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}
td{overflow-wrap:anywhere;white-space:pre-line}
.grid td{min-width:110px}
.grid td.num{min-width:0}
.grid td.link{min-width:230px}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.facts td:first-child{width:170px;color:var(--dim)}
a{color:inherit;text-decoration:underline;text-decoration-color:var(--accent);text-underline-offset:3px}
a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.strong{font-weight:600}.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad);font-weight:600}.dim{color:var(--dim)}
.faces{display:flex;flex-wrap:wrap;gap:16px}
.faces figure{margin:0;width:112px;font-size:12px;color:var(--dim);overflow-wrap:anywhere}
.faces img{width:112px;height:112px;object-fit:cover;border-radius:50%;border:2px solid var(--accent);display:block;margin-bottom:6px}
.bars{display:flex;align-items:flex-end;gap:4px;height:150px}
.bars div{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%;font-size:11px;color:var(--dim)}
.bars i{display:block;width:100%;background:var(--accent);border-radius:2px 2px 0 0}
footer{color:var(--dim);font-size:13px;margin-top:28px}
@media(max-width:640px){main{padding:24px 14px}.facts td{display:block;width:auto!important;border:0;padding:0}.facts td:last-child{padding-bottom:12px}}
@media print{:root{--bg:#fff;--panel:#fff;--line:#ccc;--text:#111;--dim:#555;--good:#166534;--warn:#92400e;--bad:#991b1b}main{max-width:none;padding:0}section{padding:12px 0;border:0;border-top:1px solid var(--line);border-radius:0}tr,figure{break-inside:avoid}}
"""


def _html_cell(cell: Cell) -> str:
    text = escape(clean(cell.text))
    if url := web_url(cell.url):
        text = f'<a href="{escape(url)}" rel="noopener noreferrer nofollow" target="_blank">{text}</a>'
    return f'<span class="{cell.tone}">{text}</span>' if cell.tone else text


def to_html(view: View, faces: list[tuple[str, str]] = ()) -> str:
    """One self-contained page. It loads nothing: opening it contacts no server."""
    parts = []
    for block in view.blocks:
        if isinstance(block, Note):
            parts.append(f'<section class="{block.tone}">{escape(clean(block.text))}</section>')
            continue
        title = f"<h2>{escape(clean(block.title))}</h2>"
        if isinstance(block, Bars):
            top = max((value for _, value in block.values), default=0) or 1
            bars = "".join(
                f'<div>{value or ""}<i style="height:{value / top * 100:.0f}%"></i>{escape(label)}</div>'
                for label, value in block.values
            )
            parts.append(f'<section>{title}<div class="bars">{bars}</div></section>')
        elif isinstance(block, Grid):
            head = "".join(
                f"<th{' class=num' if i in block.numeric else ''}>{escape(name)}</th>"
                for i, name in enumerate(block.columns)
            )
            body = "".join(
                "<tr>"
                + "".join(
                    f"<td{' class=num' if i in block.numeric else ' class=link' if cell.url else ''}>{_html_cell(cell)}</td>"
                    for i, cell in enumerate(row)
                )
                + "</tr>"
                for row in block.rows
            )
            parts.append(
                f'<section>{title}<div class="wrap"><table class="grid">'
                f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div></section>"
            )
        else:
            body = "".join(
                f"<tr><td>{escape(clean(label))}</td><td>{_html_cell(cell)}</td></tr>" for label, cell in block.rows
            )
            parts.append(f'<section>{title}<table class="facts"><tbody>{body}</tbody></table></section>')
    if faces:
        figures = "".join(
            f'<figure><img src="{src}" alt="Avatar of {escape(clean(name))}">{escape(clean(name))}</figure>'
            for name, src in faces
        )
        parts.insert(0, f'<section><h2>Avatars</h2><div class="faces">{figures}</div></section>')
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
        f"<title>Masto: {escape(clean(view.title))}</title><style>{CSS}</style></head><body><main>"
        f'<h1>{escape(clean(view.title))}</h1><p class="sub">{escape(clean(view.subtitle))}</p>'
        f"{''.join(parts)}"
        f"<footer>Masto {__version__}, saved {now()}. Public data only. The same username on two servers "
        "does not prove that they belong to the same person.</footer></main></body></html>\n"
    )


async def fetch_faces(client: Client, accounts: list[Account]) -> list[tuple[str, str]]:
    """Avatars as embedded images. Only done on request: nobody vetted these pictures."""

    async def fetch(account: Account) -> tuple[str, str] | None:
        reply = await client.get(account.avatar, accept="image/*", max_body=2 * 1024 * 1024)
        kinds = ("image/png", "image/jpeg", "image/gif", "image/webp")
        if reply.status != 200 or reply.content_type not in kinds:
            return None
        return account.handle, f"data:{reply.content_type};base64,{base64.b64encode(reply.body).decode()}"

    wanted = [account for account in accounts if account.avatar and not account.avatar.endswith("missing.png")]
    return [face for face in await asyncio.gather(*map(fetch, wanted)) if face]


def save(path: Path, content: str) -> str:
    """Write the file and return its SHA-256, for the case notes."""
    raw = content.encode("utf-8-sig" if path.suffix.lower() == ".csv" else "utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def to_json(data: dict[str, Any]) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    # Broken characters cannot be saved as they are. Written as \\udXXX they stay in the evidence.
    return re.sub("[\ud800-\udfff]", lambda match: f"\\u{ord(match[0]):04x}", text)
