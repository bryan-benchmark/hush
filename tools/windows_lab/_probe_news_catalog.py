import sqlite3
from pathlib import Path

from .guide_catalog import lookup

con = sqlite3.connect(r"C:\OHushData\indexes\guide_catalog.sqlite")
print("groups", con.execute(
    "select group_name, count(*) from channels group by group_name order by count(*) desc"
).fetchall()[:40])
print("US NEWS rows", lookup(group="US NEWS", limit=80))
print(
    "foxish",
    con.execute(
        "select number, title, group_name from channels "
        "where upper(title) like '%FOX%NEWS%' or upper(title) like '%FOX NEWS%' "
        "or upper(title) like 'US: FOX%'"
    ).fetchall(),
)
print(
    "cnnish",
    con.execute(
        "select number, title, group_name from channels "
        "where upper(title) like '%CNN%'"
    ).fetchall(),
)
print(
    "news titles with FOX or CNN",
    con.execute(
        "select number, title, group_name from channels "
        "where group_name='US NEWS' and (upper(title) like '%FOX%' or upper(title) like '%CNN%')"
    ).fetchall(),
)
