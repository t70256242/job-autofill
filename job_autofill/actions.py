"""Browser actions with self-checking.

Each kind of field has a ladder of strategies. After acting, the value is read back from the page;
if it didn't stick (React-controlled inputs, masked inputs, custom widgets...), the next strategy is
tried. The strategy that worked is returned so the site memory can start with it next time.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from playwright.async_api import Page

from .fields import Field
from .textmatch import Prefs, decline_option, match_option, norm, similarity, to_text

STRATEGIES = {
    "text": ["fill", "type", "js"],
    "textarea": ["fill", "type", "js"],
    "richtext": ["type", "js"],
    "select": ["select", "js"],
    "radio": ["check", "label", "js"],
    "toggle": ["click", "js"],
    "checkbox": ["check", "label", "js"],
    "checkbox_group": ["check", "label", "js"],
    "combobox": ["type_then_pick", "click_then_pick", "type_arrow_enter", "arrow_to_option", "type_enter"],
}
DEFAULT_OPTION_SELECTORS = ('[role="option"]', '[role="listbox"] li', '.select__option',
                            '[data-automation-id="promptOption"]', '.dropdown-item', 'ul[class*=option] li',
                            '[class*="menu"] [class*="option"]')

Chooser = Callable[[Field, list[str]], Awaitable[str | None]]


class FillError(Exception):
    pass


JS_SET_VALUE = """(el, v) => {
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype :
                el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
  el.focus(); setter.call(el, v);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  el.dispatchEvent(new Event('blur', {bubbles: true}));
}"""
JS_CLICK_LABEL = "el => (el.labels && el.labels[0] ? el.labels[0] : (el.closest('label') || el)).click()"


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def text_matches(expected: str, actual: str) -> bool:
    if not actual:
        return not expected
    e, a = norm(expected), norm(actual)
    if e == a or similarity(e, a) >= 0.85:
        return True
    de, da = _digits(expected), _digits(actual)
    if len(de) >= 6 and len(da) >= 6 and de[-7:] == da[-7:]:   # masked/reformatted phone numbers
        return True
    return len(a) > 20 and e.startswith(a[:20])                  # truncated by maxlength


async def _read_back(field: Field) -> str:
    loc = field.locator()
    if field.kind == "richtext":
        return await loc.inner_text()
    try:
        return await loc.input_value()
    except Exception:
        return await loc.evaluate("el => el.value ?? el.innerText")


# =========================================================================== text
async def _text_with(field: Field, text: str, strategy: str) -> None:
    loc = field.locator()
    if strategy == "fill":
        await loc.fill(text)
    elif strategy == "type":
        await loc.click()
        await loc.press("ControlOrMeta+a")
        await loc.press("Backspace")
        await loc.press_sequentially(text, delay=15 if len(text) < 300 else 2)
    elif strategy == "js":
        if field.kind == "richtext":
            await loc.evaluate("(el, v) => { el.focus(); el.innerText = v; "
                               "el.dispatchEvent(new InputEvent('input', {bubbles: true})); }", text)
        else:
            await loc.evaluate(JS_SET_VALUE, text)
    try:
        await loc.dispatch_event("blur")
    except Exception:
        pass


async def fill_text(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    text = to_text(value)
    if field.raw.get("maxlength") and len(text) > field.raw["maxlength"]:
        text = text[: field.raw["maxlength"]]
    await field.locator().scroll_into_view_if_needed(timeout=3000)
    last = ""
    for strategy in ladder:
        try:
            await _text_with(field, text, strategy)
            await asyncio.sleep(0.15)
            last = await _read_back(field)
            if text_matches(text, last):
                return text, strategy
        except Exception as e:
            last = f"error: {e}"
    raise FillError(f"value didn't stick (page shows {last[:60]!r})")


# =========================================================================== select
def _pick(options: list[dict], value: Any) -> dict | None:
    opt = match_option(value, options)
    if opt is None and isinstance(value, str) and re.search(r"prefer not|decline", value, re.I):
        opt = decline_option(options)
    return opt


async def fill_select(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    values = value if isinstance(value, list) else [value]
    chosen = []
    for v in values:
        opt = _pick(field.options, v)
        if opt is None:
            raise FillError(f"no option matches {v!r}; options: {[o['label'] for o in field.options][:15]}")
        chosen.append(opt)
    loc = field.locator()
    await loc.scroll_into_view_if_needed(timeout=3000)
    for strategy in ladder:
        try:
            if strategy == "select":
                if all(o.get("value") for o in chosen):
                    await loc.select_option(value=[o["value"] for o in chosen])
                else:
                    await loc.select_option(label=[o["label"] for o in chosen])
            else:
                await loc.evaluate(JS_SET_VALUE, chosen[0]["value"] or chosen[0]["label"])
            got = await loc.evaluate("el => [...el.selectedOptions].map(o => o.text.trim()).join(', ')")
            if all(norm(o["label"]) in norm(got) for o in chosen):
                return ", ".join(o["label"] for o in chosen), strategy
        except Exception:
            continue
    raise FillError("selection didn't stick")


# =========================================================================== radio / checkbox
async def _set_checked(field: Field, option_id: str | None, want: bool, ladder: list[str]) -> str:
    loc = field.locator(option_id)
    if await loc.is_checked() == want:
        return ladder[0]
    for strategy in ladder:
        try:
            if strategy == "check":
                await loc.set_checked(want, timeout=2500)
            elif strategy == "label":
                await loc.evaluate(JS_CLICK_LABEL)
            else:
                await loc.evaluate("el => el.click()")
            await asyncio.sleep(0.1)
            if await loc.is_checked() == want:
                return strategy
        except Exception:
            continue
    raise FillError("checkbox/radio state didn't change")


async def fill_radio(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    opt = _pick(field.options, value)
    if opt is None:
        raise FillError(f"no option matches {value!r}; options: {[o['label'] for o in field.options]}")
    return opt["label"], await _set_checked(field, opt["id"], True, ladder)


async def fill_toggle(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    """Yes/No style buttons that show their state with aria-pressed."""
    opt = _pick(field.options, value)
    if opt is None:
        raise FillError(f"no button matches {value!r}; buttons: {[o['label'] for o in field.options]}")
    loc = field.locator(opt["id"])
    await loc.scroll_into_view_if_needed(timeout=3000)
    for strategy in ladder:
        try:
            if await loc.get_attribute("aria-pressed") == "true":
                return opt["label"], strategy
            if strategy == "click":
                await loc.click(timeout=3000)
            else:
                await loc.evaluate("el => el.click()")
            await asyncio.sleep(0.2)
            if await loc.get_attribute("aria-pressed") == "true":
                return opt["label"], strategy
        except Exception:
            continue
    raise FillError(f"button {opt['label']!r} didn't stay pressed")


async def fill_checkbox(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    want = value if isinstance(value, bool) else norm(to_text(value)) in ("yes", "true", "1", "y", "checked", "agree")
    return ("checked" if want else "unchecked"), await _set_checked(field, None, want, ladder)


async def fill_checkbox_group(field: Field, value: Any, ladder: list[str]) -> tuple[str, str]:
    wanted = value if isinstance(value, list) else [value]
    picked = {o["id"] for v in wanted if (o := match_option(v, field.options))}
    if wanted and not picked:
        raise FillError(f"no option matches {wanted!r}")
    used = ladder[0]
    for o in field.options:
        used = await _set_checked(field, o["id"], o["id"] in picked, ladder)
    return ", ".join(o["label"] for o in field.options if o["id"] in picked), used


# =========================================================================== custom dropdowns
async def _visible_options(field: Field, selectors: tuple[str, ...]) -> tuple[Any, list[dict]]:
    """Options of THIS dropdown: from the listbox the input points to (aria-controls) when there is one,
    otherwise visible option elements on the page – never hidden ones (e.g. a phone widget's country list)."""
    loc = field.locator()
    owned = ""
    try:
        owned = await loc.evaluate("el => el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || ''")
    except Exception:
        pass
    sel = ", ".join(f"{s}:visible" for s in selectors)
    options = None
    if owned:
        scoped = field.frame.locator(f'[id="{owned}"]').locator(sel)
        if await scoped.count():
            options = scoped
    if options is None:
        options = field.frame.locator(sel)
    opts = []
    for i in range(min(await options.count(), 120)):
        try:
            el = options.nth(i)
            if "iti__" in (await el.get_attribute("class") or ""):
                continue   # phone-number widget's country list
            t = (await el.inner_text(timeout=500)).strip()
        except Exception:
            continue
        if t and len(t) < 200:
            opts.append({"label": t.split("\n")[0], "value": t, "idx": i})
    return options, opts


async def _focused_option(field: Field) -> str:
    """Label of the option the keyboard highlight is on ('' if the widget doesn't say)."""
    try:
        return (await field.locator().evaluate("""el => {
          const root = el.getRootNode();
          const byId = id => id && (root.getElementById ? root.getElementById(id) : document.getElementById(id));
          let o = byId(el.getAttribute('aria-activedescendant'));
          if (!o) {
            const lb = byId(el.getAttribute('aria-controls') || el.getAttribute('aria-owns'));
            if (lb) o = lb.querySelector('[role=option][class*=focused], [role=option][aria-selected=true], [role=option][class*=highlight], [role=option][class*=active]');
          }
          return o ? (o.innerText || o.textContent || '').trim().split('\\n')[0] : '';
        }""")) or ""
    except Exception:
        return ""


async def _combobox_state(field: Field) -> tuple[str, str]:
    """(chosen values shown, all text around the input). Libraries like React-Select empty the input and show
    the choice in a separate element – sometimes only part of it (Greenhouse shows '+44' for 'United Kingdom +44')."""
    return tuple(await field.locator().evaluate("""el => {
      const vals = [], around = [el.value || ''];
      let n = el.parentElement;
      for (let i = 0; i < 5 && n && n !== document.body; i++) {
        const others = [...n.querySelectorAll('input,select,textarea')].filter(x => x !== el && x.type !== 'hidden'
                         && x.getAttribute('aria-hidden') !== 'true' && x.offsetParent !== null);
        if (others.length) break;
        const chosen = n.querySelectorAll('[class*=single-value], [class*=multi-value__label], [class*=singleValue], [class*=multiValue] [class*=label], [class*=selected-value]');
        if (chosen.length) { chosen.forEach(c => vals.push((c.innerText || '').trim())); around.push(n.innerText || ''); break; }
        around.push(n.innerText || '');
        n = n.parentElement;
      }
      return [vals.join(' | '), around.join(' | ')];
    }"""))


async def _combobox_shows(field: Field, chosen: str, before: str = "", clicked: bool = False) -> bool:
    vals, around = await _combobox_state(field)
    if norm(chosen) and norm(chosen) in norm(vals or around):
        return True
    if vals:
        part = set(norm(vals.split(" | ")[-1]).split())
        if part and part <= set(norm(chosen).split()):   # '+44' is part of 'United Kingdom +44'
            return True
        if clicked and vals != before:                    # we clicked the option and the shown value changed
            return True
    return similarity(chosen, vals or around) > 0.8


async def _wait_options(field: Field, selectors: tuple[str, ...], timeout: float = 4.0) -> tuple[Any, list[dict]]:
    """Async dropdowns (location search etc.) load options after a delay – poll until some appear."""
    waited, step = 0.0, 0.4
    while True:
        options, opts = await _visible_options(field, selectors)
        if opts or waited >= timeout:
            return options, opts
        await asyncio.sleep(step)
        waited += step


async def peek_options(field: Field, page: Page, option_selectors: tuple[str, ...] = ()) -> list[str]:
    """Open a custom dropdown just to read its options (so they can be shown to you), then close it."""
    selectors = tuple(option_selectors) + DEFAULT_OPTION_SELECTORS
    try:
        loc = field.locator()
        await loc.scroll_into_view_if_needed(timeout=3000)
        await loc.click()
        _, opts = await _wait_options(field, selectors, timeout=3.0)
        await page.keyboard.press("Escape")
        return list(dict.fromkeys(o["label"] for o in opts))
    except Exception:
        return []


def _queries(text: str) -> list[str]:
    """'London, United Kingdom' → ['London, United Kingdom', 'London'] – search boxes often want just the city."""
    qs = [text[:60]]
    first = re.split(r"[,(/–-]", text)[0].strip()
    if first and first != text.strip():
        qs.append(first[:60])
    return qs


async def fill_combobox(field: Field, value: Any, page: Page, ladder: list[str], *,
                        option_selectors: tuple[str, ...] = (), chooser: Chooser | None = None) -> tuple[str, str]:
    selectors = tuple(option_selectors) + DEFAULT_OPTION_SELECTORS
    loc = field.locator()
    await loc.scroll_into_view_if_needed(timeout=3000)
    is_button = bool(field.raw.get("is_button"))
    tried: list[str] = []                      # what each attempt saw – goes into the error so failures can be diagnosed
    if isinstance(value, Prefs):
        # fallback answers ("MSc Computer Science", "Master's Degree", …): read the list once, settle on the option
        # that matches best, then select THAT label with every method below (typing it is the most reliable)
        label, seen = await _resolve_alternatives(field, value, page, selectors)
        if label is None and (not seen or len(seen) >= 50):
            # a search-as-you-type list shows only some options until you type: try each answer by typing it
            for alt in list(value):
                try:
                    return await fill_combobox(field, str(alt), page, [x for x in ladder if x != "arrow_to_option"],
                                               option_selectors=option_selectors, chooser=chooser)
                except FillError as e:
                    tried.append(f"{alt!r}: {str(e)[:80]}")
        if label is None:
            shown = ", ".join(seen[:8]) + ("…" if len(seen) > 8 else "")
            raise FillError(f"none of {list(value)[:3]} matches the options" + (f" ({shown})" if seen else
                                                                                 " – the list didn't open"))
        value = label
    text = to_text(value)
    alternatives = None
    for strategy in ladder:
        if is_button and strategy.startswith("type"):
            continue
        if strategy == "arrow_to_option":
            try:
                got = await _arrow_to_option(field, text, page, selectors)
                if got:
                    return got, strategy
                tried.append("arrow_to_option: highlight never reached it")
            except Exception as e:
                tried.append(f"arrow_to_option: {type(e).__name__}")
            continue
        queries = [text] if strategy == "click_then_pick" else _queries(text)
        for query in queries:
            try:
                before, _ = await _combobox_state(field)
                clicked = False
                await loc.click()
                if strategy != "click_then_pick":
                    await loc.fill("")
                    await loc.press_sequentially(query, delay=40)
                await asyncio.sleep(0.5)
                if strategy in ("type_then_pick", "click_then_pick"):
                    options, opts = await _wait_options(field, selectors)
                    if not opts:
                        best = None
                    elif alternatives:
                        best = match_option(value, opts)
                    else:
                        best = match_option(text, opts, min_score=0.5)
                    if best is None and opts and query != text:
                        best = match_option(query, opts, min_score=0.5)  # e.g. 'London' → 'London, England, UK'
                    if best is None and opts and chooser:
                        pick = await chooser(field, [o["label"] for o in opts])
                        best = match_option(pick, opts) if pick else None
                    if best is None:
                        await page.keyboard.press("Escape")
                        continue
                    await options.nth(best["idx"]).click()
                    clicked = True
                    chosen = best["label"]
                    if field.raw.get("multiple"):
                        await page.keyboard.press("Escape")   # multi-selects keep their menu open
                elif strategy == "type_arrow_enter":
                    _, opts = await _wait_options(field, selectors, timeout=2.5)
                    # React-Select highlights the first match already – ArrowDown would move past it
                    focused = await _focused_option(field)
                    if not (focused and match_option(query, [{"label": focused}], min_score=0.5)):
                        await loc.press("ArrowDown")
                        focused = await _focused_option(field)
                    if focused and not match_option(query, [{"label": focused}], min_score=0.5) and not alternatives:
                        await page.keyboard.press("Escape")
                        continue              # the highlighted option is something else – don't pick it
                    await loc.press("Enter")
                    chosen = focused or query
                    clicked = bool(focused)
                else:
                    focused = await _focused_option(field)
                    await loc.press("Enter")
                    chosen = focused if focused and match_option(query, [{"label": focused}], min_score=0.5) else query
                    clicked = chosen is focused
                await asyncio.sleep(0.4)
                if await _combobox_shows(field, chosen, before, clicked):
                    return chosen, strategy
                shown_now, _ = await _combobox_state(field)
                tried.append(f"{strategy}: chose {chosen!r}, box shows {shown_now[:40]!r}")
            except Exception as e:
                tried.append(f"{strategy}: {type(e).__name__} {str(e).splitlines()[0][:60] if str(e) else ''}".strip())
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
                continue
    raise FillError(f"couldn't pick {text!r} in custom dropdown" + (" [" + "; ".join(tried[:5]) + "]" if tried else ""))


async def _open_list(field: Field, page: Page, selectors: tuple[str, ...]):
    loc = field.locator()
    await loc.click()
    await asyncio.sleep(0.4)
    options, opts = await _wait_options(field, selectors, timeout=3.0)
    if not opts:                               # some widgets open on ArrowDown, not on click
        await loc.press("ArrowDown")
        options, opts = await _wait_options(field, selectors, timeout=2.0)
    return options, opts


async def _resolve_alternatives(field: Field, value: Prefs, page: Page, selectors) -> tuple[str | None, list[str]]:
    """Which option the fallback answers point to, e.g. Prefs(['MSc CS', "Master's Degree"]) → "Master's Degree"."""
    seen: list[str] = []
    try:
        _, opts = await _open_list(field, page, selectors)
        seen = [o["label"] for o in opts]
        best = match_option(value, opts) if opts else None
        return (best["label"] if best else None), seen
    finally:
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.2)
        except Exception:
            pass


async def _arrow_to_option(field: Field, text: str, page: Page, selectors) -> str | None:
    """Keyboard only: open the list, move the highlight down until it's on the option, press Enter.
    Works where clicking an option doesn't (menus in iframes, options outside the visible part of the list)."""
    before, _ = await _combobox_state(field)
    _, opts = await _open_list(field, page, selectors)
    target = match_option(text, opts, min_score=0.5) if opts else None
    if target is None:
        await page.keyboard.press("Escape")
        return None
    loc = field.locator()
    for _ in range(len(opts) + 2):
        focused = await _focused_option(field)
        if focused and norm(focused) == norm(target["label"]):
            await loc.press("Enter")
            await asyncio.sleep(0.4)
            if await _combobox_shows(field, target["label"], before, True):
                return target["label"]
            return None
        await loc.press("ArrowDown")
        await asyncio.sleep(0.05)
    await page.keyboard.press("Escape")
    return None


# =========================================================================== uploads
async def upload_file(field: Field, path: str | Path) -> str:
    p = Path(path)
    if not p.exists():
        raise FillError(f"file not found: {p}")
    await field.locator().set_input_files(str(p))
    return p.name


# =========================================================================== dispatcher
async def perform(field: Field, value: Any, page: Page, *, preferred: str | None = None,
                  option_selectors: tuple[str, ...] = (), chooser: Chooser | None = None,
                  signature: tuple[Any, str] | None = None) -> tuple[str, str]:
    """Fill one field. Returns (what was entered, strategy that worked)."""
    ladder = list(STRATEGIES.get(field.kind, ["default"]))
    if preferred in ladder:
        ladder.remove(preferred)
        ladder.insert(0, preferred)
    k = field.kind
    if k in ("text", "textarea", "richtext"):
        if k == "richtext" and "fill" in ladder:
            ladder.remove("fill")
        return await fill_text(field, value, ladder)
    if k == "select":
        return await fill_select(field, value, ladder)
    if k == "radio":
        return await fill_radio(field, value, ladder)
    if k == "toggle":
        return await fill_toggle(field, value, ladder)
    if k == "checkbox":
        return await fill_checkbox(field, value, ladder)
    if k == "checkbox_group":
        return await fill_checkbox_group(field, value, ladder)
    if k == "combobox":
        return await fill_combobox(field, value, page, ladder, option_selectors=option_selectors, chooser=chooser)
    if k == "signature":
        image, name = signature or (None, "")
        return await draw_signature(field, page, image, name), "draw"
    raise FillError(f"unsupported field kind {k}")


# =========================================================================== signatures
def signature_strokes(image_path: str | Path | None, width: float, height: float, *,
                      text: str = "", stride: int = 2, pad: float = 0.08) -> list[tuple[float, float, float]]:
    """Turn a signature image (or typed name) into horizontal pen strokes (x0, x1, y) in canvas pixels.

    Drawing these with the real mouse reproduces the image on any signature pad, because pads
    only record genuine pointer movement.
    """
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    if image_path:
        img = Image.open(image_path).convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img).convert("L")
    else:
        font = None
        for name in ("Pacifico.ttf", "DancingScript-Regular.ttf", "segoesc.ttf", "Brush Script.ttf",
                     "DejaVuSans-Oblique.ttf", "Arial Italic.ttf"):
            try:
                font = ImageFont.truetype(name, 64)
                break
            except OSError:
                continue
        font = font or ImageFont.load_default(size=64)
        box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text or "Signature", font=font)
        img = Image.new("L", (box[2] - box[0] + 20, box[3] - box[1] + 20), 255)
        ImageDraw.Draw(img).text((10 - box[0], 10 - box[1]), text or "Signature", fill=0, font=font)

    ink = ImageOps.invert(img).point(lambda v: 255 if v > 80 else 0)
    bbox = ink.getbbox()
    if bbox:
        img = img.crop(bbox)
    avail_w, avail_h = width * (1 - 2 * pad), height * (1 - 2 * pad)
    scale = min(avail_w / img.width, avail_h / img.height)
    w, h = max(1, int(img.width * scale)), max(1, int(img.height * scale))
    img = img.resize((w, h))
    ox, oy = (width - w) / 2, (height - h) / 2
    px = img.load()

    strokes: list[tuple[float, float, float]] = []
    for y in range(0, h, stride):
        x = 0
        while x < w:
            if px[x, y] < 128:
                x0 = x
                while x < w and px[x, y] < 128:
                    x += 1
                strokes.append((ox + x0, ox + max(x, x0 + 1), oy + y))
            x += 1
    if len(strokes) > 1500 and stride < 6:
        return signature_strokes(image_path, width, height, text=text, stride=stride + 1, pad=pad)
    return strokes


async def draw_signature(field: Field, page: Page, image_path: str | Path | None, name: str) -> str:
    loc = field.locator()
    await loc.scroll_into_view_if_needed(timeout=3000)
    box = await loc.bounding_box()
    if not box:
        raise FillError("signature canvas not visible")
    strokes = signature_strokes(image_path, box["width"], box["height"], text=name)
    m = page.mouse
    for x0, x1, y in strokes:
        await m.move(box["x"] + x0, box["y"] + y)
        await m.down()
        await m.move(box["x"] + x1, box["y"] + y, steps=2)
        await m.up()
    return f"drawn ({len(strokes)} strokes from {'image' if image_path else 'typed name'})"
