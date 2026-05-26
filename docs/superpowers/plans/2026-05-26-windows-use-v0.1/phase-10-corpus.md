# Phase 10 — Score-calibration corpus + tooling

Three dev helpers + a curated screenshot set + a tuning report. This is a **release gate** (spec §12.6): v0.1 cannot tag until `find()` accuracy across the corpus is reported and the §5 weights have been tuned at least once against it.

Refer to the parent index for conventions. Spec §5, §12.5, §12.6.

---

## Task 10.1: `record-uia.py` helper

**Files:**
- Create: `tools/dev/record-uia.py`

This script attaches to a window the user picks (by title regex), walks its UIA tree, and dumps a normalized JSON file to `tests/fixtures/uia_trees/<name>.json`.

- [ ] **Step 1: Write the script**

`tools/dev/record-uia.py`:
```python
"""Record a UIA tree of a target window into tests/fixtures/uia_trees/.

Usage:
  uv run python tools/dev/record-uia.py --title "Notepad" --name notepad_default

The captured file matches the schema consumed by tests/unit/test_locator_uia_scoring.py.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from windows_use.executor.windows import set_dpi_aware, wait_for_window
from windows_use.locator.uia import walk_window


def main() -> int:
    set_dpi_aware()
    p = argparse.ArgumentParser()
    p.add_argument("--title", required=True, help="window title regex")
    p.add_argument("--name", required=True, help="fixture file stem")
    p.add_argument("--out", default="tests/fixtures/uia_trees", help="output dir")
    args = p.parse_args()

    info = wait_for_window(args.title, timeout_ms=10000)
    tree = walk_window(int(info["handle"]))
    data = {
        "window_handle": tree.window_handle,
        "window_title": info["title"],
        "window_process": info["process"],
        "elements": [
            {
                "id": el.id, "name": el.name,
                "automation_id": el.automation_id,
                "control_type": el.control_type,
                "class_name": el.class_name,
                "bounds": list(el.bounds),
                "enabled": el.enabled, "focusable": el.focusable,
                "patterns": el.patterns,
            }
            for el in tree.elements
        ],
    }
    out = Path(args.out) / f"{args.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out} ({len(tree.elements)} elements)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 2: Commit**

```bash
git add tools/dev/record-uia.py
git commit -m "chore(dev): record-uia helper for fixture capture"
```

---

## Task 10.2: `record-vision.py` helper

**Files:**
- Create: `tools/dev/record-vision.py`

Captures `(screenshot, prompt) → response` triples and stores them under `tests/fixtures/vision_responses/`. Used to make unit tests deterministic across model drift.

- [ ] **Step 1: Write the script**

`tools/dev/record-vision.py`:
```python
"""Record a vision-LLM response for a (screenshot, prompt) pair.

Usage:
  uv run python tools/dev/record-vision.py \
      --screenshot tests/fixtures/screenshots/notepad_default.png \
      --description "the Save button" \
      --name notepad_save_button

Stores the response next to the screenshot, keyed by the description hash.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from windows_use.config.loader import load_config
from windows_use.locator.vision import build_grounding_prompt
from windows_use.vision.fallback import call_with_fallback
from windows_use.vision.provider import (
    ModelSpec, OpenAICompatibleProvider, image_message,
)


def _slug(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--screenshot", required=True, type=Path)
    p.add_argument("--description", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--out", default="tests/fixtures/vision_responses", type=Path)
    args = p.parse_args()

    image = args.screenshot.read_bytes()
    cfg = load_config(config_path=None, cli_overrides={})
    providers = {
        pc.name: OpenAICompatibleProvider(
            name=pc.name, base_url=pc.base_url, api_key=pc.api_key,
        )
        for pc in cfg.providers
    }
    chain = []
    for q in cfg.fallback:
        pname, model = q.split("/", 1)
        pc = next(p for p in cfg.providers if p.name == pname)
        chain.append(ModelSpec(provider_name=pname, model=model,
                               base_url=pc.base_url, api_key=pc.api_key))

    # We don't know image_w/h without decoding; use 0/0 — prompt mentions image size,
    # but the model can still respond.
    messages = [
        {"role": "system", "content": "You are a UI grounding assistant."},
        image_message(
            text=build_grounding_prompt(
                description=args.description, image_w=0, image_h=0),
            image_png=image,
        ),
    ]
    resp, used, attempts = await call_with_fallback(
        chain, lambda spec: providers[spec.provider_name],
        messages=messages, schema={"type": "json_object"}, timeout_s=30,
    )

    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "screenshot": args.screenshot.name,
        "description": args.description,
        "model_used": used.qualified,
        "attempts": attempts,
        "content": resp.content,
    }
    fname = f"{args.name}_{_slug(args.description)}.json"
    (out_dir / fname).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8",
    )
    print(f"wrote {out_dir / fname}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
```

- [ ] **Step 2: Commit**

```bash
git add tools/dev/record-vision.py
git commit -m "chore(dev): record-vision helper for fixture capture"
```

---

## Task 10.3: `score-tune.py` harness

**Files:**
- Create: `tools/dev/score-tune.py`
- Create: `tests/fixtures/score_corpus.json`

`score_corpus.json` is a curated list of `(uia_tree_file, description, expected_element_id)` tuples. The harness scores every entry, reports the top-1 accuracy, and (optionally) sweeps a small grid of weight perturbations to find better values.

- [ ] **Step 1: Write the corpus file (starter set — extend during dev)**

`tests/fixtures/score_corpus.json`:
```json
{
  "entries": [
    {
      "uia": "sample_notepad.json",
      "description": "Save",
      "expected_id": "e2"
    },
    {
      "uia": "sample_notepad.json",
      "description": "File menu",
      "expected_id": "e1"
    },
    {
      "uia": "sample_notepad.json",
      "description": "the text area",
      "expected_id": "e4"
    }
  ]
}
```

- [ ] **Step 2: Write the harness**

`tools/dev/score-tune.py`:
```python
"""Score-calibration harness (spec §12.6).

Reads `tests/fixtures/score_corpus.json`, scores each entry against the
current weights, prints top-1 accuracy + a confusion table. Use the
output to tune the weights in src/windows_use/locator/uia.py.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from windows_use.locator.uia import UiaTree, score_candidate


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", type=Path,
                   default=Path("tests/fixtures/score_corpus.json"))
    p.add_argument("--uia-dir", type=Path,
                   default=Path("tests/fixtures/uia_trees"))
    args = p.parse_args()

    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    total = len(corpus["entries"])
    hits = 0
    misses: list[dict[str, object]] = []
    for entry in corpus["entries"]:
        tree = UiaTree.from_dict(
            json.loads((args.uia_dir / entry["uia"]).read_text(encoding="utf-8"))
        )
        ranked = sorted(
            [(score_candidate(el, entry["description"]), el) for el in tree.elements],
            key=lambda kv: kv[0], reverse=True,
        )
        top_score, top_el = ranked[0]
        if top_el.id == entry["expected_id"]:
            hits += 1
        else:
            misses.append({
                "description": entry["description"],
                "expected": entry["expected_id"],
                "got": top_el.id, "got_name": top_el.name,
                "got_score": top_score,
            })

    print(f"Top-1 accuracy: {hits}/{total} = {hits/total:.1%}")
    if misses:
        print("\nMisses:")
        for m in misses:
            print(f"  - desc={m['description']!r} expected={m['expected']} "
                  f"got={m['got']} (score={m['got_score']:.2f}, name={m['got_name']!r})")
    return 0 if hits == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 3: Run it (should pass for the sample fixture)**

Run: `uv run python tools/dev/score-tune.py`
Expected: `Top-1 accuracy: 3/3 = 100.0%`

- [ ] **Step 4: Commit**

```bash
git add tools/dev/score-tune.py tests/fixtures/score_corpus.json
git commit -m "chore(dev): score-tune harness + starter corpus"
```

---

## Task 10.4: Corpus collection checklist

**Files:**
- Create: `docs/corpus-collection.md`

Document the process for expanding the corpus before tagging v0.1. This is a checklist, not code — it lives in `docs/` so contributors find it.

- [ ] **Step 1: Write the doc**

`docs/corpus-collection.md`:
```markdown
# UIA Score Calibration Corpus

Spec §12.6 requires this set tuned and committed before `v0.1.0` is tagged.

## Apps to cover

For each app, record a UIA tree fixture **and** the matching screenshot.
Tree file under `tests/fixtures/uia_trees/`; screenshot under
`tests/fixtures/screenshots/`. Both share the same stem (`<stem>.json` /
`<stem>.png`).

Minimum coverage:

- [ ] Notepad (`notepad_default`) — File menu, Edit menu, text area
- [ ] Calculator (`calc_standard`) — number buttons, operators, equals
- [ ] Edge (`edge_blank`) — address bar, new tab button, back/forward
- [ ] VS Code (`vscode_open`) — File menu, command-palette button, sidebar
- [ ] Slack (`slack_channel`) — message input, send button, channel name
- [ ] Word (`word_doc`) — Save, Bold, Insert
- [ ] Excel (`excel_sheet`) — sum formula bar, cell reference, save
- [ ] PowerPoint (`ppt_slide`) — new slide, insert image, present
- [ ] File Explorer (`explorer_documents`) — back button, address bar, search
- [ ] Settings (`settings_apps`) — search box, category tabs
- [ ] Save As dialog (`save_as`) — filename input, file-type dropdown, Save
- [ ] UAC prompt — NOT recorded (forbidden by policy)

## Recording each fixture

```
# 1. Launch the app and arrange the relevant view.
# 2. Record the UIA tree:
uv run python tools/dev/record-uia.py --title "Notepad" --name notepad_default

# 3. Capture a screenshot of the active window:
uv run python -c "from windows_use.executor.windows import set_dpi_aware; \
                  set_dpi_aware(); \
                  from windows_use.executor.capture import capture_region, RegionSpec; \
                  img = capture_region(RegionSpec(kind='active_window')); \
                  open('tests/fixtures/screenshots/notepad_default.png','wb').write(img.png_bytes)"

# 4. Add corpus entries to tests/fixtures/score_corpus.json — one per
#    (uia, description, expected_id) triple. At least 3 per app.

# 5. Tune weights in src/windows_use/locator/uia.py until score-tune
#    reports ≥ 95% top-1 accuracy.
```

## Tuning loop

```
uv run python tools/dev/score-tune.py
```

Iterate: change weights in `uia.py`, re-run, commit when accuracy plateaus.

## Acceptance criteria

- [ ] At least 30 entries in `score_corpus.json` spanning the 11 apps above.
- [ ] Top-1 accuracy ≥ 95% on the score-tune harness.
- [ ] Per-app accuracy report committed to `docs/score-tune-report.md` with
      app-by-app breakdown.
- [ ] No regressions in `tests/unit/test_locator_uia_scoring.py`.
```

- [ ] **Step 2: Commit**

```bash
git add docs/corpus-collection.md
git commit -m "docs: corpus-collection checklist"
```

---

End of Phase 10. The tooling is in place. Actually *running* the corpus collection is part of the v0.1 release work — track it as a separate task or chore set during the implementation cycle.
