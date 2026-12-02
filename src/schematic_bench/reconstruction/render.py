"""Render both final files with the same pinned KiCad and compare fixed canvases."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pymupdf


def rasterize(pdf: Path, output: Path, dpi: int):
    with pymupdf.open(pdf) as document:
        if len(document) != 1:
            raise ValueError(f"Expected one rendered page, got {len(document)}")
        page = document[0]
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), colorspace=pymupdf.csGRAY, alpha=False)
        pixmap.save(output)
        return np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width).copy()


def compare_renders(reference_pdf: Path, candidate_pdf: Path, output: Path, *, dpi=200, tolerance_mm=2.54, minimum_f1=0.9, registration: dict | None = None):
    reference = rasterize(reference_pdf, output / "reference.png", dpi)
    candidate = rasterize(candidate_pdf, output / "candidate.png", dpi)
    canvas_equal = reference.shape == candidate.shape
    if registration is not None:
        scale, (tx, ty) = registration["scale"], registration["translation_mm"]
        matrix = np.asarray([[scale, 0, tx * dpi / 25.4], [0, scale, ty * dpi / 25.4]], dtype=np.float64)
        # Expand bounds before warping: do not clip remote extras off the page.
        points = np.asarray([[0, 0], [reference.shape[1], reference.shape[0]], [tx * dpi / 25.4, ty * dpi / 25.4], [scale * candidate.shape[1] + tx * dpi / 25.4, scale * candidate.shape[0] + ty * dpi / 25.4]])
        lower = np.floor(points.min(axis=0)).astype(int)
        upper = np.ceil(points.max(axis=0)).astype(int)
        target_size = tuple((upper - lower).tolist())
        if target_size[0] * target_size[1] > 100_000_000:
            raise ValueError("Registered render exceeds the 100-million-pixel resource limit")
        matrix[:, 2] -= lower
        candidate = cv2.warpAffine(candidate, matrix, target_size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=255)
        shift = np.asarray([[1, 0, -lower[0]], [0, 1, -lower[1]]], dtype=np.float64)
        reference = cv2.warpAffine(reference, shift, target_size, flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    height = max(reference.shape[0], candidate.shape[0])
    width = max(reference.shape[1], candidate.shape[1])
    # Top-left fixed sheet coordinates. No crop-to-fit or geometric registration.
    def pad(array):
        result = np.full((height, width), 255, dtype=np.uint8)
        result[:array.shape[0], :array.shape[1]] = array
        return result
    reference, candidate = pad(reference), pad(candidate)
    a, b = reference < 220, candidate < 220
    count_a, count_b = int(a.sum()), int(b.sum())
    tolerance_px = tolerance_mm * dpi / 25.4
    to_a = cv2.distanceTransform((~a).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE) if count_a else None
    to_b = cv2.distanceTransform((~b).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE) if count_b else None
    matched_a = a & (to_b <= tolerance_px + 1e-6) if to_b is not None else np.zeros_like(a)
    matched_b = b & (to_a <= tolerance_px + 1e-6) if to_a is not None else np.zeros_like(b)
    recall = float(matched_a.sum()) / count_a if count_a else 1.0
    precision = float(matched_b.sum()) / count_b if count_b else float(not count_a)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    fine_tolerance_px = 0.254 * dpi / 25.4
    fine_recall = float(np.count_nonzero(to_b[a] <= fine_tolerance_px + 1e-6)) / count_a if count_a and count_b else 0.0
    fine_precision = float(np.count_nonzero(to_a[b] <= fine_tolerance_px + 1e-6)) / count_b if count_a and count_b else 0.0
    fine_f1 = 2 * fine_precision * fine_recall / (fine_precision + fine_recall) if fine_precision + fine_recall else 0.0
    max_a = float(to_b[a].max()) if count_a and count_b else None
    max_b = float(to_a[b].max()) if count_a and count_b else None
    maximum_px = max(max_a, max_b) if max_a is not None and max_b is not None else None
    coverage_ok = maximum_px is not None and maximum_px <= tolerance_px + 1e-6
    canvas_accepted = canvas_equal or registration is not None
    passed = bool(canvas_accepted and count_a and count_b and f1 >= minimum_f1 and coverage_ok)
    overlay = np.full((height, width, 3), 255, dtype=np.uint8)
    overlay[a | b] = (90, 90, 90)
    overlay[a & ~matched_a] = (45, 45, 220)  # red: missing reference ink
    overlay[b & ~matched_b] = (40, 160, 30)  # green: extra candidate ink
    union = a | b
    if union.any():
        ys, xs = np.where(union)
        y0, y1 = max(0, int(ys.min()) - 35), min(height, int(ys.max()) + 36)
        x0, x1 = max(0, int(xs.min()) - 35), min(width, int(xs.max()) + 36)
    else:
        y0, y1, x0, x1 = 0, height, 0, width
    # All previews share one crop; cropping never enters metric computation.
    cv2.imwrite(str(output / "overlay.png"), overlay[y0:y1, x0:x1])
    cv2.imwrite(str(output / "reference-detail.png"), reference[y0:y1, x0:x1])
    cv2.imwrite(str(output / "candidate-detail.png"), candidate[y0:y1, x0:x1])
    issues = []
    if not canvas_accepted:
        issues.append({"code": "paper_size", "message": "Rendered sheet dimensions differ"})
    if not count_a or not count_b:
        issues.append({"code": "blank_render", "message": "One or both electrical-content renders are blank"})
    if f1 < minimum_f1 or not coverage_ok:
        issues.append({"code": "render_fidelity", "message": "Electrical render fails foreground F1 or maximum ink distance", "foreground_f1": f1, "minimum_f1": minimum_f1, "maximum_ink_distance_mm": maximum_px * 25.4 / dpi if maximum_px is not None else None, "maximum_allowed_distance_mm": tolerance_mm})
    return {"passed": passed, "issues": issues, "foreground_precision": precision, "foreground_recall": recall, "foreground_f1": f1, "fine_detail_f1_at_0_254_mm": fine_f1, "fine_detail_gates_acceptance": False, "maximum_ink_distance_mm": maximum_px * 25.4 / dpi if maximum_px is not None else None, "reference_ink_pixels": count_a, "candidate_ink_pixels": count_b, "same_canvas": canvas_equal, "dpi": dpi, "tolerance_mm": tolerance_mm, "minimum_f1": minimum_f1, "registration": registration or "none", "drawing_sheet_scored": False, "artifacts": {"reference": str(output / "reference-detail.png"), "candidate": str(output / "candidate-detail.png"), "overlay": str(output / "overlay.png")}}
