"""Drawing a View: colours and tables for people, plain lines for pipes."""

from __future__ import annotations

import re

from rich.box import SIMPLE_HEAD
from rich.cells import cell_len
from rich.console import Console, Group
from rich.table import Table
from rich.text import Text

from .view import MEANING, Bars, Cell, Facts, Grid, Note, View

STYLES = {"strong": "bold green", "good": "green", "warn": "yellow", "bad": "bold red", "dim": "dim"}

# Names and bios are written by strangers. Escape sequences could rewrite the
# screen, and right-to-left marks could disguise a name or a link. Lone surrogates
# (\ud800-\udfff) are not valid text at all: printing or saving one is an error.
UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")

LOGO = """\
███╗   ███╗ █████╗ ███████╗████████╗ ██████╗
████╗ ████║██╔══██╗██╔════╝╚══██╔══╝██╔═══██╗
██╔████╔██║███████║███████╗   ██║   ██║   ██║
██║╚██╔╝██║██╔══██║╚════██║   ██║   ██║   ██║
██║ ╚═╝ ██║██║  ██║███████║   ██║   ╚██████╔╝
╚═╝     ╚═╝╚═╝  ╚═╝╚══════╝   ╚═╝    ╚═════╝"""


def clean(text: str) -> str:
    return UNSAFE.sub("", text)


def _styled(cell: Cell) -> Text:
    return Text(clean(cell.text), style=STYLES.get(cell.tone, ""), overflow="fold")


def _bars(block: Bars) -> Table:
    table = Table.grid(padding=(0, 1))
    top = max((value for _, value in block.values), default=0) or 1
    for label, value in block.values:
        width = round(value / top * 40)
        table.add_row(
            Text(label, "dim"), Text("█" * width or ("▏" if value else ""), "blue"), Text(str(value or ""), "dim")
        )
    return table


def _grid(block: Grid, width: int) -> tuple[Table, list[str]]:
    """A table that keeps URLs whole and drops the least useful columns when space is short."""
    longest = [
        max(cell_len(name), *(cell_len(clean(row[i].text)) for row in block.rows)) if block.rows else 0
        for i, name in enumerate(block.columns)
    ]
    # Columns with nothing in them only steal width from the others
    used = [i for i in range(len(block.columns)) if any(row[i].text for row in block.rows)]
    rigid = {i for i in used if i in block.numeric or i in block.optional or any(row[i].url for row in block.rows)}

    def room() -> int:
        """What is left for the columns that can wrap."""
        return width - sum(longest[i] for i in used if i in rigid) - 3 * (len(used) - 1)

    def wanted() -> int:
        return sum(min(longest[i], 14) for i in used if i not in rigid)

    hidden = []
    for i in block.optional:
        if i in used and room() < wanted():
            used.remove(i)
            hidden.append(block.columns[i])
    if room() < wanted():  # still too narrow: long URLs have to wrap after all
        rigid -= {i for i in rigid if i not in block.numeric}
    flexible = [i for i in used if i not in rigid]
    share, sizes = max(room(), 8 * len(flexible)), dict(enumerate(longest))
    for count, i in zip(range(len(flexible), 0, -1), sorted(flexible, key=lambda i: longest[i]), strict=True):
        sizes[i] = min(longest[i], share // count)
        share -= sizes[i]
    table = Table(box=SIMPLE_HEAD, show_edge=False, pad_edge=False, padding=(0, 2, 0, 0), header_style="dim")
    for i in used:
        table.add_column(block.columns[i], justify="right" if i in block.numeric else "left", width=sizes[i])
    for row in block.rows:
        table.add_row(*(_styled(row[i]) for i in used))
    return table, hidden


def show(console: Console, view: View, *, explain: bool = False) -> None:
    """Draw a view for a person."""
    console.print()
    console.print(Text(clean(view.title), "bold"), Text(clean(view.subtitle), "dim"))
    for block in view.blocks:
        console.print()
        if isinstance(block, Note):
            console.print(Text(clean(block.text), STYLES.get(block.tone, "")))
            continue
        console.print(Text(clean(block.title), "bold blue"))
        if isinstance(block, Grid):
            table, hidden = _grid(block, console.width)
            console.print(table)
            if hidden:
                console.print(Text(f"Not shown in this narrow window: {', '.join(hidden)}", "dim"))
        elif isinstance(block, Bars):
            console.print(_bars(block))
        elif isinstance(block, Facts):
            table = Table.grid(padding=(0, 2))
            table.add_column(style="dim", max_width=max(24, console.width // 3), overflow="fold")
            table.add_column(overflow="fold")
            explained = set()
            for label, cell in block.rows:
                value: Text | Group = _styled(cell)
                if explain and label in MEANING and label not in explained:
                    explained.add(label)
                    value = Group(value, Text(MEANING[label], "italic dim cyan"))
                table.add_row(Text(clean(label)), value)
            console.print(table)


def plain(view: View, *, explain: bool = False) -> str:
    """The same content for a pipe: one item per line, tab-separated, nothing wrapped."""
    lines = [f"# {clean(view.title)}: {clean(view.subtitle)}"]

    def flat(cell: Cell) -> str:
        return " ".join(clean(cell.text).split())

    for block in view.blocks:
        if isinstance(block, Note):
            lines.append(f"# {clean(block.text)}")
            continue
        lines.append(f"\n# {block.title}")
        if isinstance(block, Grid):
            lines.append("# " + "\t".join(block.columns))
            lines += ["\t".join(flat(cell) for cell in row) for row in block.rows]
        elif isinstance(block, Bars):
            lines += [f"{label}\t{value}" for label, value in block.values]
        else:
            previous = ""
            for label, cell in block.rows:
                previous = label or previous
                note = f"\t({MEANING[label]})" if explain and label in MEANING else ""
                lines.append(f"{clean(previous)}\t{flat(cell)}{note}")
    return "\n".join(lines) + "\n"
