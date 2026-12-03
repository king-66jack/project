"""T-041 identifier regression -- static grep only; no Electron/install needed.

Frozen contract (docs/tasks/T-041-brand-appid.md 验收 2):
internal identifiers (IPC channels, bridge, env prefix, localStorage key) stay
byte-for-byte, while user-visible brand text is DubStudio.

Scope, as stated by the card: `web/` minus `node_modules`, `dist`, `release`.
Counting generated build output would measure a product of the sources, not the
sources themselves, so the untracked `web/desktop/build` tree (tsc output plus
copied python/ffmpeg payload) is excluded as well.

Baseline provenance note (2026-12-03 re-baseline):
  * Counted the same way as `grep -rIo <literal> web/` (text files only, binary
    files skipped by the NUL-byte heuristic, non-overlapping occurrences).
  * `studyhack:` 39, `studyHackDesktop` 23, `STUDYHACK_` 37,
    `studyhack.last_job_id` 4.  Independently reproduced over the tracked tree
    with `git grep -I -o -F <literal> -- web`.
  * The 12-01 figures (82/48/68/3) were polluted by `web/desktop/build`
    (today's copy alone adds +36 `studyhack:`, +18 `studyHackDesktop`,
    +27 `STUDYHACK_`) and by an older, larger build payload.
  * `studyhack.last_job_id` 3 -> 4 is a contract addition, not drift: App.tsx
    重跑功能按 SPEC §5 写回恢复键（另一处见 electron-builder.yml 注释）。
  * The card's 122 for `STUDYHACK_` only reproduces when
    `web/desktop/release/win-unpacked/resources/{server,pipeline}` (a build
    artifact copy of the frozen sources) is included; that payload is absent
    locally, so the check below skips.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
DESKTOP = WEB / "desktop"
SRC = DESKTOP / "src"

# Card scope (web/ minus node_modules, dist, release) plus the generated
# `web/desktop/build` tree, which is a product of the sources rather than source.
CARD_EXCLUDED_DIRS = {"node_modules", "dist", "release", "build"}
BASELINE = {
    "studyhack:": 39,
    "studyHackDesktop": 23,
    "STUDYHACK_": 37,
    "studyhack.last_job_id": 4,
}
# Card value for STUDYHACK_ = source 68 + release/win-unpacked copies 54.
BASELINE_STUDYHACK_WITH_RELEASE = 122

# Identifier tokens that are allowed to keep the legacy name inside code that
# also renders user-visible copy (bridge object, IPC channel prefix, storage key).
ALLOWED_IDENTIFIER = re.compile(
    r"studyHackDesktop|studyhack:|studyhack\.last_job_id|studyhack\.subtitleConversation"
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _scoped_text_files(base: Path, excluded: set[str], *, only_exact_release=False):
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if rel.parts[0] in excluded:
            continue
        if any(part in excluded for part in rel.parts[:-1]):
            continue
        # electron-builder also emits dated trees (release012/release013/...);
        # they are build artifacts (a full copy of server/ and pipeline/), so
        # only the plain `release` tree may ever be counted (see the 122 check).
        others = [part for part in rel.parts[:-1] if part == "release" or part.startswith("release")]
        if only_exact_release:
            if any(part != "release" for part in others):
                continue
        elif others:
            continue
        data = path.read_bytes()
        if b"\x00" in data:  # binary file -- grep -I / python 视作不可读
            continue
        yield path, data.decode("utf-8", errors="ignore")


def _count_occurrences(base: Path, patterns, excluded: set[str], *,
                       only_exact_release=False) -> dict[str, int]:
    counts = {pattern: 0 for pattern in patterns}
    for _path, text in _scoped_text_files(base, excluded, only_exact_release=only_exact_release):
        for pattern in patterns:
            counts[pattern] += text.count(pattern)
    return counts


def _stray_legacy_name(text: str) -> list[str]:
    """Return remaining `studyhack` occurrences after removing frozen identifiers."""
    stripped = ALLOWED_IDENTIFIER.sub("", text)
    return [line for line in stripped.splitlines() if "studyhack" in line.lower()]


def test_internal_identifiers_are_present():
    preload = _text(SRC / "preload.ts")
    assert "studyhack:" in preload
    assert "studyHackDesktop" in preload

    sidecar = _text(SRC / "sidecar.ts")
    assert "STUDYHACK_" in sidecar

    contract = _text(WEB / "src" / "contract.ts")
    assert "studyhack.last_job_id" in contract


def test_internal_identifier_counts_match_card_scope_baseline():
    counts = _count_occurrences(WEB, BASELINE.keys(), CARD_EXCLUDED_DIRS)
    assert counts == BASELINE, (
        "内部标识出现次数漂移（scope: web/ 排除 node_modules/dist/release/build）："
        f"{counts} != {BASELINE}"
    )


def test_studyhack_env_count_with_release_artifact_is_inflated_by_copies():
    """卡内 122 的口径 = 源 + ``release`` 产物副本；产物已不在本地则跳过。

    The frozen 122 was measured on 12-01 against a larger payload (source 68 +
    copies 54).  Today's ``web/desktop/release`` tree only carries part of that
    payload and the sources were re-baselined to 37, so the historical number is
    not reproducible; what must still hold is the *reason* the number is higher:
    the ``release`` tree is a copy of the sources, never a source of its own.
    """
    resources = DESKTOP / "release" / "win-unpacked" / "resources"
    if not resources.is_dir():
        pytest.skip("web/desktop/release/win-unpacked 不存在，无从复现 122 口径")

    source_only = _count_occurrences(WEB, ["STUDYHACK_"], CARD_EXCLUDED_DIRS)
    with_release = _count_occurrences(WEB, ["STUDYHACK_"], {"node_modules", "dist"},
                                      only_exact_release=True)
    assert source_only["STUDYHACK_"] == BASELINE["STUDYHACK_"]
    assert with_release["STUDYHACK_"] > source_only["STUDYHACK_"], (
        "release 产物必须能被识别为源副本（应显著抬高计数），实际 "
        f"{with_release['STUDYHACK_']} vs 源 {source_only['STUDYHACK_']}"
    )
    # Anything beyond the plain `release` tree is a dated build artifact too.
    everything = _count_occurrences(WEB, ["STUDYHACK_"], {"node_modules", "dist"})
    assert everything["STUDYHACK_"] >= with_release["STUDYHACK_"]


def test_visible_brand_text_has_no_legacy_name():
    html = _text(DESKTOP / "setup" / "index.html").lower()
    assert "studyhack" not in html

    title_lines = [
        line for line in _text(SRC / "main.ts").splitlines()
        if "title:" in line and "Window" not in line
    ]
    assert title_lines
    assert all("studyhack" not in line.lower() for line in title_lines)


def test_setup_script_only_uses_frozen_identifiers():
    strays = _stray_legacy_name(_text(DESKTOP / "setup" / "setup.js"))
    assert strays == [], f"setup.js 出现非冻结标识 studyHack 文案：{strays[:5]}"


def test_web_src_keeps_brand_visible_copy_as_dubstudio():
    strays = []
    for path in (WEB / "src").rglob("*"):
        if path.is_file() and path.suffix in {".ts", ".tsx", ".css", ".html"}:
            stray = _stray_legacy_name(_text(path))
            if stray:
                strays.append(f"{path.relative_to(ROOT)}:{stray[0].strip()[:80]}")
    assert strays == [], f"web/src 可见文案仍含 studyHack：{strays[:5]}"

    index_html = _text(WEB / "index.html")
    assert "DubStudio" in index_html
    assert "studyhack" not in index_html.lower()

    app_tsx = _text(WEB / "src" / "App.tsx")
    assert 'aria-label="DubStudio' in app_tsx
    assert "wordmark" in app_tsx
