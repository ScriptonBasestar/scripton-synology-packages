"""Compile a shared installation form and its translations into DSM wizard JSON."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .tomltable import ManifestError, Table

_OUTPUTS = {"en": "install_uifile", "ko": "install_uifile_krn"}
_KEY = re.compile(r"wizard_[a-z][a-z0-9_]*")
_TOKEN = re.compile(r"@[A-Z][A-Z0-9_]*@")


@dataclass(frozen=True)
class Text:
    en: str
    ko: str

    def translate(self, language: str) -> str:
        return self.en if language == "en" else self.ko


def _text(table: Table, name: str) -> Text:
    translations = table.get_table(name)
    text = Text(translations.get_str("en"), translations.get_str("ko"))
    translations.finish()
    if not text.en.strip() or not text.ko.strip():
        raise ManifestError(f"{translations.ctx}: missing translation")
    if sorted(_TOKEN.findall(text.en)) != sorted(_TOKEN.findall(text.ko)):
        raise ManifestError(f"{translations.ctx}: placeholders differ between translations")
    return text


@dataclass(frozen=True)
class WizardField:
    """Language-independent input constraints and localized labels for a form field."""

    key: str
    kind: str
    label: Text
    required: bool
    description: Text | None
    default: str | None
    choices: tuple[tuple[str, Text], ...]
    pattern: str | None
    error: Text | None
    min_length: int | None
    max_length: int | None
    when: dict[str, str]
    different_from: str | None

    def render(self, language: str) -> dict:
        item = {"type": self.kind}
        if self.description:
            item["desc"] = self.description.translate(language)
        field = {"key": self.key, "desc": self.label.translate(language)}
        if self.default is not None:
            field["defaultValue"] = self.default
        if self.choices:
            field["editable"] = False
            field["store"] = [[value, label.translate(language)] for value, label in self.choices]
        validator = {"allowBlank": not self.required}
        if self.pattern and self.error:
            validator["regex"] = {"expr": self.pattern, "errorText": self.error.translate(language)}
        if self.min_length is not None:
            validator["minLength"] = self.min_length
        if self.max_length is not None:
            validator["maxLength"] = self.max_length
        field["validator"] = validator
        item["subitems"] = [field]
        return item


def _field(item: Table, kind: str) -> WizardField:
    if kind not in ("textfield", "password", "combobox"):
        raise ManifestError(f"{item.ctx}: unsupported field type {kind}")
    key = item.get_str("key", _KEY)
    label = _text(item, "label")
    required = item.get_bool("required")
    description = _text(item, "description") if item.has("description") else None
    default = item.get_str("default") if item.has("default") else None
    if kind == "password" and default is not None:
        raise ManifestError(f"{item.ctx}: password fields cannot have defaults")
    choices = {}
    pattern = error = minimum = maximum = None
    if kind == "combobox":
        for index, raw in enumerate(item.get_list("choices")):
            choice = Table(raw, f"{item.ctx}.choices[{index}]")
            value = choice.get_str("value")
            if value in choices:
                raise ManifestError(f"{choice.ctx}: duplicate option {value}")
            choices[value] = _text(choice, "label")
            choice.finish()
        if not choices or default not in choices:
            raise ManifestError(f"{item.ctx}: expected choices and a matching default")
    else:
        if kind == "password" and item.has("printable_ascii") and item.get_bool("printable_ascii"):
            pattern = "/^[!-~]*$/"
            error = Text(
                "Use printable ASCII characters without spaces.",
                "공백을 제외한 인쇄 가능한 ASCII 문자만 사용하세요.",
            )
        if pattern is None and item.has("pattern"):
            pattern = item.get_str("pattern")
            error = _text(item, "error")
        if item.has("min_length"):
            minimum = item.get_int("min_length")
        if item.has("max_length"):
            maximum = item.get_int("max_length")
        if (minimum is not None and minimum < 1) or (maximum is not None and maximum < 1):
            raise ManifestError(f"{item.ctx}: lengths must be positive")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ManifestError(f"{item.ctx}: min_length exceeds max_length")
    conditions = item.get_table("when") if item.has("when") else None
    when = {}
    if conditions:
        for controller in conditions.raw():
            if not _KEY.fullmatch(controller):
                raise ManifestError(f"{conditions.ctx}: invalid controller {controller}")
            when[controller] = conditions.get_str(controller)
        if not when:
            raise ManifestError(f"{conditions.ctx}: expected at least one condition")
    different = item.get_str("different_from", _KEY) if item.has("different_from") else None
    return WizardField(
        key,
        kind,
        label,
        required,
        description,
        default,
        tuple(choices.items()),
        pattern,
        error,
        minimum,
        maximum,
        when,
        different,
    )


def load_wizard(path: Path) -> tuple[list[tuple[Text, list[WizardField | Text]]], Text | None]:
    """Read one form, rejecting duplicate fields and incomplete translations."""
    try:
        form = Table(tomllib.loads(path.read_text(encoding="utf-8")), str(path))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    dynamic = form.get_bool("dynamic") if form.has("dynamic") else False
    steps = []
    keys = set()
    fields = {}
    for index, raw in enumerate(form.get_list("steps")):
        step = Table(raw, f"{form.ctx}.steps[{index}]")
        title = _text(step, "title")
        items = []
        for position, entry in enumerate(step.get_list("items")):
            item = Table(entry, f"{step.ctx}.items[{position}]")
            kind = item.get_str("type")
            if kind == "notice":
                items.append(_text(item, "description"))
            else:
                field = _field(item, kind)
                if field.key in keys:
                    raise ManifestError(f"{item.ctx}: duplicate field {field.key}")
                if not dynamic and (field.when or field.different_from):
                    raise ManifestError(f"{item.ctx}: conditional fields require dynamic = true")
                for controller, value in field.when.items():
                    if controller not in fields or value not in dict(fields[controller].choices):
                        raise ManifestError(
                            f"{item.ctx}: unknown preceding option {controller}={value}"
                        )
                if field.different_from and field.different_from not in fields:
                    raise ManifestError(f"{item.ctx}: expected a preceding field for comparison")
                fields[field.key] = field
                keys.add(field.key)
                items.append(field)
            item.finish()
        if not items:
            raise ManifestError(f"{step.ctx}: empty step")
        step.finish()
        steps.append((title, items))
    reinstall = _text(form, "reinstall") if form.has("reinstall") else None
    if reinstall and _TOKEN.search(reinstall.en):
        raise ManifestError(f"{path}: reinstall instructions must be plain text")
    form.finish()
    if not keys:
        raise ManifestError(f"{path}: expected at least one input field")
    if dynamic and "wizard_share_name" not in fields:
        raise ManifestError(f"{path}: dynamic forms require wizard_share_name")
    return steps, reinstall


def render_wizards(directory: Path) -> tuple[dict[str, str], Text | None]:
    """Return templates before assembly substitutes package and channel values."""
    steps, reinstall = load_wizard(directory / "install.toml")
    outputs = {}
    for language, filename in _OUTPUTS.items():
        pages = [
            {
                "step_title": title.translate(language),
                "items": [
                    item.render(language)
                    if isinstance(item, WizardField)
                    else {"desc": item.translate(language)}
                    for item in items
                ],
            }
            for title, items in steps
        ]
        outputs[filename] = json.dumps(pages, ensure_ascii=False, indent=2) + "\n"
    return outputs, reinstall


def render_install_helpers(directory: Path, forms: dict[str, str]) -> dict[str, tuple[str, int]]:
    """Package the localized options and the DSM-version-specific installation entry point."""
    path = directory / "install.toml"
    if not tomllib.loads(path.read_text(encoding="utf-8")).get("dynamic"):
        return {name: (template, 0o644) for name, template in forms.items()}
    steps, _ = load_wizard(path)
    rules = {
        field.key: {"when": field.when, "differentFrom": field.different_from}
        for _, items in steps
        for field in items
        if isinstance(field, WizardField) and (field.when or field.different_from)
    }
    shared = directory.parents[3] / "shared/wizard"
    entry = (shared / "install_uifile.sh").read_text(encoding="utf-8")
    script = (shared / "install_form.js").read_text(encoding="utf-8")
    result = {
        name.replace("install_uifile", "install_options"): (template, 0o644)
        for name, template in forms.items()
    }
    result["install_form.js"] = (script.replace("__FIELD_RULES__", json.dumps(rules)), 0o644)
    for name in forms:
        result[name + ".sh"] = (entry, 0o755)
    return result
