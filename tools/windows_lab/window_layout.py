"""Arrange BlueStacks HD-Player windows on the Windows work area.

Open-model / Cursor / desk use this when instances are off-screen, tiny, or
stacked — so operators and computer-use can see the picture. ADB capture does
not need the window visible; layout is for humans and desktop aiming.

Standard on this desk PC: ``left_stack`` — player 0 top-left, player 1
bottom-left, each under half screen width so Cursor stays on the right.

```powershell
python -m tools.windows_lab windows list
python -m tools.windows_lab windows layout --mode auto
python -m tools.windows_lab windows layout --mode left_stack
python -m tools.windows_lab windows layout --mode fill --instances "player 0"
python -m tools.windows_lab windows layout --mode split --instances "player 0" "player 1"
python -m tools.windows_lab windows layout --mode grid
```
"""

from __future__ import annotations

import json
import math
import os
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .instances import get_instance, list_instances

# Machine default when auto / desk / alive heal tiles windows.
DEFAULT_MODE = "left_stack"
VALID_MODES = frozenset({"auto", "fill", "split", "grid", "left_stack"})

user32 = ctypes.windll.user32
SW_RESTORE = 9
SW_SHOW = 5
SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040
HWND_TOP = 0
# BlueStacks Android surface is 16:9 (1600x900). Fit that aspect inside each tile
# so the host chrome does not fight a portrait cell and jump back.
ASPECT = 16 / 9


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


@dataclass
class WorkArea:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass
class PlayerWindow:
    pid: int
    title: str
    hwnd: int
    instance_id: str | None
    left: int
    top: int
    width: int
    height: int


def work_area() -> WorkArea:
    """Primary monitor work area (excludes taskbar)."""
    rect = RECT()
    # SPI_GETWORKAREA = 0x0030
    if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
        # Fallback: full primary screen
        return WorkArea(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    return WorkArea(rect.left, rect.top, rect.right, rect.bottom)


def _layout_pref_path(root: Path | None = None) -> Path:
    from .config import ensure_data_layout
    from .coverage_farm import indexes_dir

    return indexes_dir(ensure_data_layout(root)) / "window_layout.json"


def default_layout_mode(root: Path | None = None) -> str:
    """Resolved tile mode for this PC: env → indexes/window_layout.json → left_stack."""
    env = (os.environ.get("OHUSH_WINDOW_LAYOUT") or "").strip().lower()
    if env in VALID_MODES:
        return env
    try:
        raw = json.loads(_layout_pref_path(root).read_text(encoding="utf-8"))
        mode = str(raw.get("mode") or "").strip().lower()
        if mode in VALID_MODES:
            return mode
    except Exception:
        pass
    return DEFAULT_MODE


def set_layout_pref(mode: str, *, root: Path | None = None, why: str = "") -> dict[str, Any]:
    """Persist machine-local layout mode (desk/auto honor this)."""
    mode = (mode or "").strip().lower()
    if mode not in VALID_MODES:
        raise ValueError(f"bad mode {mode!r}; use {'|'.join(sorted(VALID_MODES))}")
    path = _layout_pref_path(root)
    payload = {
        "mode": mode,
        "why": why
        or "player 0 top-left + player 1 bottom-left, <50% width; Cursor keeps the right half",
        "set_utc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {**payload, "path": str(path)}


def _fit_16x9_pin(
    x: int, y: int, w: int, h: int, *, pin: str = "center"
) -> tuple[int, int, int, int]:
    """16:9 fit; pin left/top/center inside the cell (left_stack uses left+top)."""
    w, h = max(320, _even(w)), max(180, _even(h))
    if w / h > ASPECT:
        nw = _even(int(h * ASPECT))
        nh = _even(h)
        if pin in {"left", "left_top", "left_bottom"}:
            return (x, y if pin != "left_bottom" else y + (h - nh), nw, nh)
        return (x + (w - nw) // 2, y, nw, nh)
    nw = _even(w)
    nh = _even(int(w / ASPECT))
    if pin in {"top", "left_top"}:
        return (x, y, nw, nh)
    if pin in {"bottom", "left_bottom"}:
        return (x, y + (h - nh), nw, nh)
    return (x, y + (h - nh) // 2, nw, nh)


def _enum_hd_players() -> list[PlayerWindow]:
    """All HD-Player main windows with a title (one PowerShell pass)."""
    import subprocess

    title_to_id: dict[str, str] = {}
    for row in list_instances():
        t = str(row.get("window_title") or "").strip()
        if t:
            title_to_id[t] = str(row["id"])

    ps = r"""
Add-Type -ErrorAction SilentlyContinue @'
using System;
using System.Runtime.InteropServices;
public class OhushWin {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L,T,R,B; }
}
'@
Get-Process HD-Player -ErrorAction SilentlyContinue |
  Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } |
  ForEach-Object {
    $rr = New-Object OhushWin+RECT
    [void][OhushWin]::GetWindowRect($_.MainWindowHandle, [ref]$rr)
    '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $_.Id, $_.MainWindowTitle, ([int64]$_.MainWindowHandle),
      $rr.L, $rr.T, ($rr.R-$rr.L), ($rr.B-$rr.T)
  }
"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=20,
        )
        raw = r.stdout or ""
    except Exception:  # noqa: BLE001
        raw = ""

    out: list[PlayerWindow] = []
    for line in raw.splitlines():
        parts = line.strip().split("|", 6)
        if len(parts) != 7:
            continue
        pid_s, title, hwnd_s, left_s, top_s, w_s, h_s = parts
        if not title.startswith("BlueStacks App Player"):
            continue
        try:
            out.append(
                PlayerWindow(
                    pid=int(pid_s),
                    title=title,
                    hwnd=int(hwnd_s),
                    instance_id=title_to_id.get(title),
                    left=int(left_s),
                    top=int(top_s),
                    width=int(w_s),
                    height=int(h_s),
                )
            )
        except ValueError:
            continue

    order = {str(row["id"]): i for i, row in enumerate(list_instances())}

    def _key(p: PlayerWindow) -> tuple:
        if p.instance_id and p.instance_id in order:
            return (0, order[p.instance_id], p.title)
        return (1, 999, p.title)

    out.sort(key=_key)
    return out


def list_player_windows() -> list[dict[str, Any]]:
    return [
        {
            "pid": p.pid,
            "title": p.title,
            "hwnd": p.hwnd,
            "instance_id": p.instance_id,
            "left": p.left,
            "top": p.top,
            "width": p.width,
            "height": p.height,
        }
        for p in _enum_hd_players()
    ]


def _even(n: int) -> int:
    """Even pixel size (gdigrab / x264 friendly)."""
    n = int(n)
    return n if n % 2 == 0 else n - 1


def _fit_16x9(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    """Largest 16:9 rect centered in the cell (covers display without portrait fight)."""
    w, h = max(320, _even(w)), max(180, _even(h))
    if w / h > ASPECT:
        # cell wider than 16:9 — letterbox horizontally
        nw = _even(int(h * ASPECT))
        nh = _even(h)
        return (x + (w - nw) // 2, y, nw, nh)
    # cell taller / equal — letterbox vertically
    nw = _even(w)
    nh = _even(int(w / ASPECT))
    return (x, y + (h - nh) // 2, nw, nh)


def _left_stack_rects(area: WorkArea, n: int) -> list[tuple[int, int, int, int]]:
    """Left column stack: under 50% screen width, player 0 top / player 1 bottom.

    Right half of the work area stays clear for Cursor / chat.
    """
    if n <= 0:
        return []
    # Cap column under half width; prefer true 16:9 of each vertical slot.
    slot_h = max(180, area.height // max(1, n))
    ideal_w = _even(int(slot_h * ASPECT))
    max_w = _even(max(320, int(area.width * 0.49)))
    col_w = min(ideal_w, max_w)
    out: list[tuple[int, int, int, int]] = []
    for i in range(n):
        y0 = area.top + i * slot_h
        h = slot_h if i < n - 1 else (area.bottom - y0)
        pin = "left_top" if i == 0 else ("left_bottom" if i == n - 1 else "left")
        out.append(_fit_16x9_pin(area.left, y0, col_w, h, pin=pin))
    return out


def _tile_rects(area: WorkArea, n: int, *, mode: str) -> list[tuple[int, int, int, int]]:
    """Return n (x, y, w, h) window rects covering the work area (16:9 fitted)."""
    if n <= 0:
        return []
    if mode == "left_stack":
        return _left_stack_rects(area, n)
    cells: list[tuple[int, int, int, int]] = []
    if mode == "fill" or n == 1:
        cells = [(area.left, area.top, area.width, area.height)]
    elif mode == "split" or (mode == "auto" and n == 2):
        if area.width >= area.height:
            w = area.width // 2
            cells = [
                (area.left, area.top, w, area.height),
                (area.left + w, area.top, area.width - w, area.height),
            ][:n]
        else:
            h = area.height // 2
            cells = [
                (area.left, area.top, area.width, h),
                (area.left, area.top + h, area.width, area.height - h),
            ][:n]
    else:
        cols = math.ceil(math.sqrt(n))
        rows = math.ceil(n / cols)
        cell_w = area.width // cols
        cell_h = area.height // rows
        for i in range(n):
            c = i % cols
            r = i // cols
            x = area.left + c * cell_w
            y = area.top + r * cell_h
            w = cell_w if c < cols - 1 else (area.right - x)
            h = cell_h if r < rows - 1 else (area.bottom - y)
            cells.append((x, y, w, h))
    return [_fit_16x9(x, y, w, h) for x, y, w, h in cells]


def _resolve_players(instance_ids: list[str] | None) -> list[PlayerWindow]:
    players = _enum_hd_players()
    if not instance_ids:
        return players
    wanted: list[PlayerWindow] = []
    by_id = {p.instance_id: p for p in players if p.instance_id}
    by_title = {p.title: p for p in players}
    for iid in instance_ids:
        # Accept player 0 / player 1 aliases as well as engine ids.
        try:
            resolved = str(get_instance(iid).get("id") or iid)
        except KeyError:
            resolved = str(iid)
        if resolved in by_id:
            wanted.append(by_id[resolved])
            continue
        if iid in by_id:
            wanted.append(by_id[iid])
            continue
        # Allow raw window title or engine name → lookup registry title
        try:
            inst = get_instance(iid)
            title = str(inst.get("window_title") or "")
            if title in by_title:
                wanted.append(by_title[title])
                continue
        except KeyError:
            pass
        if iid in by_title:
            wanted.append(by_title[iid])
            continue
        raise RuntimeError(f"no HD-Player window for instance {iid!r}; live={[p.title for p in players]}")
    return wanted


def _move(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    import time

    # Strip maximized / minimized so SetWindowPos can stick on Qt HD-Player.
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.05)
    GWL_STYLE = -16
    WS_MAXIMIZE = 0x01000000
    try:
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        if style & WS_MAXIMIZE:
            user32.SetWindowLongW(hwnd, GWL_STYLE, style & ~WS_MAXIMIZE)
            user32.ShowWindow(hwnd, SW_RESTORE)
    except Exception:
        pass

    def _at_target() -> bool:
        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return (
            abs(rect.left - x) <= 12
            and abs(rect.top - y) <= 12
            and abs((rect.right - rect.left) - w) <= 24
            and abs((rect.bottom - rect.top) - h) <= 24
        )

    for attempt in range(5):
        user32.SetWindowPos(
            hwnd,
            HWND_TOP,
            int(x),
            int(y),
            int(w),
            int(h),
            SWP_SHOWWINDOW,
        )
        # MoveWindow is sometimes honored when SetWindowPos is not (Qt).
        try:
            user32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True)
        except Exception:
            pass
        time.sleep(0.12 + attempt * 0.05)
        if _at_target():
            return True
    return False


def _windows_overlap(a: dict[str, Any], b: dict[str, Any], *, min_overlap_px: int = 80) -> bool:
    """True if two placed/live window rects overlap enough to steal clicks."""
    ax1, ay1 = int(a.get("left") or a.get("x") or 0), int(a.get("top") or a.get("y") or 0)
    aw, ah = int(a.get("width") or a.get("w") or 0), int(a.get("height") or a.get("h") or 0)
    bx1, by1 = int(b.get("left") or b.get("x") or 0), int(b.get("top") or b.get("y") or 0)
    bw, bh = int(b.get("width") or b.get("w") or 0), int(b.get("height") or b.get("h") or 0)
    ax2, ay2, bx2, by2 = ax1 + aw, ay1 + ah, bx1 + bw, by1 + bh
    ox = max(0, min(ax2, bx2) - max(ax1, bx1))
    oy = max(0, min(ay2, by2) - max(ay1, by1))
    return (ox * oy) >= (min_overlap_px * min_overlap_px)


def _patch_gl_win(engine: str, x: int, y: int, h: int) -> None:
    """Persist geometry into bluestacks.conf so a relaunch opens on-tile."""
    from .config import DEFAULT_BLUESTACKS_CONF

    path = DEFAULT_BLUESTACKS_CONF
    text = path.read_text(encoding="utf-8", errors="replace")
    replacements = {
        f"bst.instance.{engine}.gl_win_x": str(int(x)),
        f"bst.instance.{engine}.gl_win_y": str(int(y)),
        f"bst.instance.{engine}.gl_win_height": str(int(h)),
    }
    lines = []
    seen: set[str] = set()
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if "=" in raw and not raw.startswith("#"):
            key, _, _val = raw.partition("=")
            key = key.strip()
            if key in replacements:
                nl = "\n" if line.endswith("\n") else ""
                lines.append(f'{key}="{replacements[key]}"{nl}')
                seen.add(key)
                continue
        lines.append(line)
    for key, val in replacements.items():
        if key not in seen:
            lines.append(f'{key}="{val}"\n')
    path.write_text("".join(lines), encoding="utf-8")


def _relaunch_at(
    instance_id: str,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Stop → patch conf → launch. Qt BlueStacks often ignores live MoveWindow."""
    import time

    from .instances import get_instance, launch_bluestacks, stop_bluestacks, wait_for_adb

    # Never kill a capturing / hold player to fix tiling — that yanked P1 off FS.
    try:
        from .adb_gate import refuse_mutate

        why = refuse_mutate(instance_id, root=root, op="windows_relaunch")
        if why:
            return {
                "instance_id": instance_id,
                "skipped": True,
                "reason": why,
                "moved": False,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
            }
    except Exception:
        pass

    inst = get_instance(instance_id, root)
    engine = str(inst.get("engine") or instance_id)
    stop = stop_bluestacks(instance_id, root=root, wait_sec=60)
    _patch_gl_win(engine, x, y, h)
    # VM may be down after stop — launch engine only; launchApp refused if already up.
    launch = launch_bluestacks(inst, launch_app=True)
    # Wait for window to appear, then nudge once more
    placed = False
    for _ in range(40):
        time.sleep(1.0)
        live = [p for p in _enum_hd_players() if p.instance_id == instance_id]
        if not live:
            continue
        placed = _move(live[0].hwnd, x, y, w, h)
        if placed:
            break
    try:
        wait_for_adb(inst, seconds=30)
    except Exception:  # noqa: BLE001
        pass
    return {
        "instance_id": instance_id,
        "stop_ok": bool(stop.get("ok")),
        "launch": launch,
        "moved": placed,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
    }


def layout_windows(
    *,
    mode: str | None = None,
    instance_ids: list[str] | None = None,
    focus: str | None = None,
    relaunch_stuck: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Tile running BlueStacks windows over the primary work area.

    Modes:
      auto       — honor machine pref (default left_stack); else 1 fill / 2 split / 3+ grid
      left_stack — left column, <50% width: player 0 top, player 1 bottom (Cursor right)
      fill       — one instance covers the display (16:9 fitted)
      split      — two side-by-side
      grid       — equal cells

    Some Qt HD-Player windows ignore live MoveWindow. Pass relaunch_stuck=True
    to stop/patch bluestacks.conf/launch those so they open on-tile.
    """
    pref = default_layout_mode(root)
    mode = (mode or pref or "auto").lower().strip()
    if mode not in VALID_MODES:
        raise ValueError(f"bad mode {mode!r}; use {'|'.join(sorted(VALID_MODES))}")

    area = work_area()
    players = _resolve_players(instance_ids)
    if not players:
        return {
            "ok": False,
            "error": "no_hd_player_windows",
            "work_area": area.__dict__,
            "placed": [],
            "pref_mode": pref,
        }

    effective = mode
    if mode == "auto":
        # Machine standard (this PC): left_stack so Cursor keeps the right half.
        if pref and pref != "auto":
            effective = pref
        else:
            effective = DEFAULT_MODE

    if effective == "fill" and len(players) > 1 and not focus:
        effective = DEFAULT_MODE if pref in {DEFAULT_MODE, "auto"} else "grid"

    if focus:
        focused = [p for p in players if p.instance_id == focus or p.title == focus]
        others = [p for p in players if p not in focused]
        if focused and effective == "fill":
            players = focused[:1]
        elif focused:
            players = focused + others

    tiles = _tile_rects(area, len(players), mode=effective)
    placed: list[dict[str, Any]] = []
    stuck: list[dict[str, Any]] = []
    relaunched: list[dict[str, Any]] = []
    # Skip live MoveWindow when already on-tile — desk called this every tick and
    # shook Streamers mid-open (dump_dead / guide thrash amplifier).
    _TOL = 32
    for player, (x, y, w, h) in zip(players, tiles):
        already = (
            abs(int(player.left) - int(x)) <= _TOL
            and abs(int(player.top) - int(y)) <= _TOL
            and abs(int(player.width) - int(w)) <= _TOL
            and abs(int(player.height) - int(h)) <= _TOL
        )
        if already:
            ok_move = True
            did_move = False
        else:
            ok_move = _move(player.hwnd, x, y, w, h)
            did_move = bool(ok_move)
        # Always stamp conf so the next launch opens on-tile even if live move fails.
        if player.instance_id:
            try:
                engine = str(get_instance(player.instance_id).get("engine") or player.instance_id)
                _patch_gl_win(engine, x, y, h)
            except Exception:
                pass
        row = {
            "instance_id": player.instance_id,
            "title": player.title,
            "pid": player.pid,
            "hwnd": player.hwnd,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "moved": did_move,
            "already_tiled": already,
        }
        placed.append(row)
        if not ok_move:
            stuck.append(row)
            if relaunch_stuck and player.instance_id:
                relaunched.append(
                    _relaunch_at(player.instance_id, x, y, w, h, root=root)
                )
        if focus and (player.instance_id == focus or player.title == focus):
            user32.SetForegroundWindow(player.hwnd)

    # Detect remaining overlap from live geometry (move may lie / snap back).
    live = {p.instance_id: p for p in _enum_hd_players() if p.instance_id}
    overlapping: list[str] = []
    ids = [p.get("instance_id") for p in placed if p.get("instance_id")]
    for i, a_id in enumerate(ids):
        pa = live.get(a_id)
        if not pa:
            continue
        a_rect = {
            "left": pa.left,
            "top": pa.top,
            "width": pa.width,
            "height": pa.height,
        }
        for b_id in ids[i + 1 :]:
            pb = live.get(b_id)
            if not pb:
                continue
            b_rect = {
                "left": pb.left,
                "top": pb.top,
                "width": pb.width,
                "height": pb.height,
            }
            if _windows_overlap(a_rect, b_rect):
                overlapping.extend([a_id, b_id])
    overlapping = sorted(set(overlapping))

    ok = (not stuck and not overlapping) or (
        relaunch_stuck and bool(relaunched) and all(r.get("moved") for r in relaunched)
    )
    return {
        "ok": ok,
        "mode": mode,
        "pref_mode": pref,
        "effective_mode": effective,
        "work_area": {
            "left": area.left,
            "top": area.top,
            "right": area.right,
            "bottom": area.bottom,
            "width": area.width,
            "height": area.height,
        },
        "placed": placed,
        "stuck": stuck,
        "overlapping": overlapping,
        "relaunched": relaunched,
        "hint": (
            None
            if ok
            else "Qt HD-Player ignored MoveWindow — re-run with --relaunch-stuck "
            "(stop → patch gl_win_* → launch) or drag the BlueStacks top chrome."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="BlueStacks HD-Player window layout")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="List HD-Player windows + rects")
    pref = sub.add_parser("pref", help="Show or set machine-local default layout mode")
    pref.add_argument(
        "--set",
        dest="set_mode",
        default=None,
        choices=sorted(VALID_MODES),
        help="Persist default mode (desk/auto honor this)",
    )
    pref.add_argument("--why", default="")
    lay = sub.add_parser("layout", help="Tile windows over the primary work area")
    lay.add_argument(
        "--mode",
        default=None,
        choices=sorted(VALID_MODES),
        help="default=machine pref (left_stack on this PC)",
    )
    lay.add_argument(
        "--instances",
        nargs="*",
        default=None,
        help="Instance ids (default: all running HD-Player titles we know)",
    )
    lay.add_argument(
        "--focus",
        default=None,
        help="Bring this instance to front (and fill-only target when --mode fill)",
    )
    lay.add_argument(
        "--relaunch-stuck",
        action="store_true",
        help="If Qt ignores MoveWindow: stop, patch bluestacks.conf gl_win_*, relaunch",
    )
    args = p.parse_args(argv)
    if args.cmd == "list":
        area = work_area()
        print(
            json.dumps(
                {
                    "work_area": area.__dict__,
                    "pref_mode": default_layout_mode(),
                    "windows": list_player_windows(),
                },
                indent=2,
            )
        )
        return 0
    if args.cmd == "pref":
        if args.set_mode:
            out = set_layout_pref(args.set_mode, why=str(args.why or ""))
        else:
            out = {"mode": default_layout_mode(), "path": str(_layout_pref_path())}
        print(json.dumps(out, indent=2))
        return 0
    if args.cmd == "layout":
        report = layout_windows(
            mode=args.mode,
            instance_ids=args.instances or None,
            focus=args.focus,
            relaunch_stuck=bool(args.relaunch_stuck),
        )
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") else 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
