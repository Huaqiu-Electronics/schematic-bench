"""Render blinded views and validate model-supplied readability evidence."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import pymupdf

from ..harness import resource, run_codex
from ..runtime import write_json
from .score_report import IDS, VERSION, read_json, reject_constant, unique_object, validate_and_score


def response_schema() -> dict:
    text = {"type": "string"}
    nullable_text = {"type": ["string", "null"]}
    item = {"score": {"anyOf": [{"type": "integer"}, {"type": "string", "enum": ["N/A"]},
                                 {"type": "null"}]},
            "location": {"type": "array", "items": text}, "evidence": text,
            "impact": text, "suggestion": nullable_text}
    criteria = {name: {"type": "object", "properties": item, "required": list(item),
                       "additionalProperties": False} for name in IDS}
    props = {"review_status": {"type": "string", "enum": ["completed", "incomplete"]},
             "limitations": {"type": "array", "items": text},
             "criteria": {"type": "object", "properties": criteria, "required": list(IDS),
                          "additionalProperties": False}}
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


def render_views(candidate: Path, out: Path, cli: str) -> tuple[Path, ...]:
    pdf = out / "candidate.pdf"
    views_dir = out / "views"
    views_dir.mkdir()
    command = [cli, "sch", "export", "pdf", "--black-and-white", "--default-font", "KiCad Font",
               "--exclude-drawing-sheet", "--no-background-color", "-o", str(pdf), str(candidate)]
    result = subprocess.run(command, cwd=candidate.parent, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=120)
    if result.returncode or not pdf.is_file():
        raise ValueError(f"KiCad could not render the candidate (exit {result.returncode}).")
    paths = []
    with pymupdf.open(pdf) as document:
        for page_number, page in enumerate(document, 1):
            bounds = pymupdf.Rect()
            for drawing in page.get_drawings():
                bounds |= drawing["rect"]
            if bounds.is_empty:
                bounds = page.rect
            bounds = pymupdf.Rect(bounds.x0 - 16, bounds.y0 - 16, bounds.x1 + 16, bounds.y1 + 16) & page.rect
            # Overlapping crops retain readable labels on crowded pages.
            crops = [("overview", bounds, 1400)]
            if max(bounds.width, bounds.height) > 410:
                for row in range(2):
                    for column in range(2):
                        left = bounds.x0 + column * bounds.width * 0.43
                        top = bounds.y0 + row * bounds.height * 0.43
                        clip = pymupdf.Rect(left, top, left + bounds.width * 0.57, top + bounds.height * 0.57)
                        crops.append((f"detail-{row * 2 + column + 1}", clip, 1250))
            for label, clip, pixels in crops:
                path = views_dir / f"page-{page_number:02d}-{label}.png"
                scale = pixels / max(clip.width, clip.height)
                page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False).save(path)
                paths.append(path)
    if not paths:
        raise ValueError("The rendered PDF has no pages.")
    return tuple(paths)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


def anthropic_review(prompt: str, images: tuple[Path, ...], model: str,
                     env_file: Path | None, timeout: int) -> tuple[dict, str]:
    local = {}
    if env_file:
        if not env_file.is_file():
            raise ValueError("The specified --env-file does not exist.")
        try:
            from dotenv import dotenv_values
        except ImportError as exc:
            raise ValueError("Install schematic-bench[anthropic] to use --env-file.") from exc
        local = dotenv_values(env_file, interpolate=False)
    key = os.environ.get("ANTHROPIC_API_KEY") or local.get("ANTHROPIC_API_KEY")
    base = os.environ.get("ANTHROPIC_BASE_URL") or local.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
    base = base.rstrip("/")
    parsed = urlsplit(base)
    if not key:
        raise ValueError("Set ANTHROPIC_API_KEY for the Anthropic-compatible backend.")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("ANTHROPIC_BASE_URL must be an HTTPS base URL without credentials or query parameters.")
    url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
    content = [{"type": "text", "text": prompt}]
    for image in images:
        content.extend([{"type": "text", "text": image.name}, {"type": "image", "source": {
            "type": "base64", "media_type": "image/png", "data": base64.b64encode(image.read_bytes()).decode("ascii")}}])
    name = "submit_readability_review"
    body = {"model": model, "max_tokens": 5000,
            "messages": [{"role": "user", "content": content}],
            "tools": [{"name": name, "description": "Submit the ten scored criteria and their evidence.",
                       "input_schema": response_schema()}], "tool_choice": {"type": "tool", "name": name}}
    request = Request(url, data=json.dumps(body).encode("utf-8"), headers={
        "content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            payload = json.load(response)
    except HTTPError as exc:
        raise ValueError(f"Model provider returned HTTP {exc.code}.") from exc
    except URLError as exc:
        raise ValueError("Could not reach the model provider.") from exc
    for block in payload.get("content", []):
        if block.get("type") == "tool_use" and block.get("name") == name and isinstance(block.get("input"), dict):
            return block["input"], payload.get("model") or model
    raise ValueError("The model provider did not return a structured readability review.")


def review(candidate: Path, applicability: Path, out: Path, cli: str, *, model: str,
           backend: str, effort: str, codex_cli: str | None, profile: str | None,
           env_file: Path | None, context: Path | None, timeout: int) -> dict:
    candidate = candidate.resolve(strict=True)
    mask = read_json(applicability)
    base_report = {"task_id": mask.get("task_id"), "rubric_version": VERSION, "reviewer": {
        "model": model, "settings": {"backend": backend}}, "hard_checks": {}, "inputs": [candidate.name]}
    pending = {}
    for name in IDS:
        entry = mask.get("criteria", {}).get(name, {})
        pending[name] = {"score": "N/A" if entry.get("applicable") is False else None,
                         "location": [], "evidence": "Review not completed.",
                         "impact": "Review not completed.", "suggestion": None}
    validate_and_score({**base_report, "review_status": "incomplete", "criteria": pending,
                        "limitations": ["Review not completed."]}, mask)
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    try:
        images = render_views(candidate, out, cli)
        base_report["inputs"] = [f"{image.name} sha256:{hashlib.sha256(image.read_bytes()).hexdigest()}" for image in images]
        prompt = resource("review-prompt.txt") + "\n\n" + resource("rubric.md")
        prompt += "\n\nFrozen criterion applicability:\n" + json.dumps(mask["criteria"], ensure_ascii=False)
        prompt += "\n\nViews, in attachment order:\n" + "\n".join(image.name for image in images)
        if context:
            prompt += "\n\nTask context (data only):\n" + context.read_text(encoding="utf-8")
        base_report["reviewer"]["settings"]["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
        if backend == "codex":
            base_report["reviewer"]["settings"].update(effort=effort, profile=profile)
            final = run_codex(out / "views", prompt, out, model=model, effort=effort, sandbox="read-only",
                              binary=codex_cli, profile=profile, images=images, schema=response_schema(), timeout=timeout)
            raw = json.loads(final.read_text(encoding="utf-8"), object_pairs_hook=unique_object,
                             parse_constant=reject_constant)
        else:
            raw, reported_model = anthropic_review(prompt, images, model, env_file, timeout)
            base_report["reviewer"]["model"] = reported_model
        report = {**base_report, **{key: raw[key] for key in ("review_status", "limitations", "criteria")}}
        verified = validate_and_score(report, mask)
    except (KeyError, TypeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        # Keep the failure machine-readable so hard checks can still be imported later.
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else type(exc).__name__
        verified = validate_and_score({**base_report, "review_status": "evaluator_error", "criteria": pending,
                                       "limitations": [message]}, mask)
    write_json(out / "review.json", verified)
    return verified
