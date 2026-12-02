"""Machine-readable JSON plus a standalone HTML inspection report."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path


LABELS = {"file_validity": "文件与工具链", "native": "可见器件、参数与端子身份", "topology": "电气连接", "symbol_layout": "电气端子位置", "graphics": "电气路径（文字内容另作连续评分）", "render": "纯电气图形渲染"}
SCORE_LABELS = {
    "native": ("可见器件与参数", 25), "electrical_positions": ("电气端子位置", 15),
    "connectivity": ("电气连接", 35), "electrical_paths": ("电气路径", 10),
    "annotation_text": ("说明文字内容（连续分）", 5), "electrical_render": ("纯电气图形渲染", 10),
}


def _image(path: str | Path) -> str:
    path = Path(path)
    suffix = "jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "png"
    return f"data:image/{suffix};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def write_report(report: dict, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    (output / "report.json").write_text(raw + "\n", encoding="utf-8")
    escape = html.escape
    gates = report.get("checks", {})
    rows = "".join(f'<tr><td>{LABELS.get(key, key)}</td><td class="{"pass" if check["passed"] else "fail"}">{"通过" if check["passed"] else "未通过"}</td><td>{len(check.get("issues", []))}</td></tr>' for key, check in gates.items())
    issues = ""
    for check in gates.values():
        for item in check.get("issues", []):
            evidence = {k: v for k, v in item.items() if k not in {"code", "message"}}
            detail = '<details><summary>展开差异证据</summary><pre>' + escape(json.dumps(evidence, ensure_ascii=False, indent=2)) + '</pre></details>' if evidence else ''
            issues += f'<li><b>{escape(item["code"])}</b> {escape(item["message"])}{detail}</li>'
    accepted = [item for check in gates.values() for item in check.get("accepted_differences", [])]
    accepted_html = "".join(f'<li>{escape(item["message"])}<br>{escape(item["acceptance_reason"])}</li>' for item in accepted)
    result_label = report.get("match_label", "合格" if report["passed"] else "未吻合 / 评价未完成")
    figures = ""
    for key, path in gates.get("render", {}).get("artifacts", {}).items():
        if Path(path).is_file():
            label = {"reference": "参考：纯电气图形", "candidate": "逆向：纯电气图形", "overlay": "电气图形差异叠加：红色为缺失，绿色为多出"}[key]
            figures += f'<figure><figcaption>{label}</figcaption><img src="{_image(path)}" alt="{label}"></figure>'
    source = report.get("inputs", {}).get("source_image", {}).get("path")
    if source and Path(source).is_file():
        figures += f'<details><summary>测试输入图片（仅上下文，不参与双 CAD 判分）</summary><img src="{_image(source)}" alt="source"></details>'
    notice = "<p class=notice>自检：候选文件与参考文件字节相同。这验证评价链路，不代表任何模型的逆向能力。</p>" if report.get("identical_inputs") else ""
    diagnosis = report.get("diagnostic_score")
    score = f"{diagnosis:.2f} / 100" if diagnosis is not None else "未计算"
    points = report.get("score_breakdown", {})
    score_rows = "".join(f'<tr><td>{label}</td><td>{points[key]:.4f}</td><td>{weight}</td></tr>' for key, (label, weight) in SCORE_LABELS.items() if key in points)
    text_check = gates.get("graphics", {}).get("annotations", {})
    text_html = ""
    if text_check:
        text_html = f'<p>说明文字内容 F1：{text_check["character_f1"]:.6%}，得分 {points.get("annotation_text", 0):.4f} / 5。按字符重合连续计分，忽略位置、换行和文本对象拆分；该项没有二值通过门槛。位号、可见核心参数及引脚编号由器件和端子检查负责。</p>'
        text_html += '<details><summary>说明文字内容差异和字符匹配</summary><pre>' + escape(json.dumps(text_check, ensure_ascii=False, indent=2)) + '</pre></details>'
    content = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>原理图忠实重建检查报告</title><style>
body{{font:15px/1.65 system-ui,sans-serif;max-width:1200px;margin:35px auto;padding:0 24px;color:#162331;background:#fafbfc}}
h1{{font-size:27px}}h2{{font-size:20px}}.pass{{color:#137440}}.fail{{color:#b42318}}.notice{{background:#fff3cd;padding:14px;border-radius:8px}}
table{{border-collapse:collapse;width:100%;background:white}}td,th{{text-align:left;padding:10px;border-bottom:1px solid #dce2e8}}
img{{max-width:100%;background:white;border:1px solid #dce2e8}}figure{{margin:24px 0}}figcaption{{font-weight:600;margin-bottom:8px}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef1f5;padding:16px}}li{{margin:6px 0}}
</style><h1>原理图忠实重建检查报告</h1>
<p><b class="{"pass" if report["passed"] else "fail"}">{escape(result_label)}</b> · 状态：{escape(report["status"])} · KiCad：{escape(str(report.get("environment", {}).get("observed_version", "未确认")))}</p>
<p>诊断分：{score}。诊断分不替代合格判定；全部必检项通过才能合格。</p>{notice}
<p>范围：单页、任意原生器件。策略：{escape(report.get('policy', '—'))}。电气连接严格匹配；电气端子、符号外形和路径按几何相似判断。允许一次全局等比缩放和平移，局部几何容差 {report.get('config', {}).get('symbol_position_tolerance_mm', '—')} mm。隐藏名称、类型、字段存储名和多单元组织不计分；非电气对象的位置不计分，文字和装饰从计分渲染中移除。有限 O/0 标识符视觉歧义保留为接受记录。</p>
<p>纯电气图形前景 F1 门槛：{report.get('config', {}).get('minimum_render_f1', '—')}；最大墨迹距离仍须 ≤ {report.get('config', {}).get('render_tolerance_mm', '—')} mm。“完全吻合”表示全部必检项通过；连续文字分可低于满分，不表示文件、坐标、文字或像素完全相同。</p>
<h2>分数明细</h2><table><thead><tr><th>评分项</th><th>实得分</th><th>满分</th></tr></thead><tbody>{score_rows}</tbody></table>
<p>总分 = 25×f(q_native) + 15×f(q_position) + 35×连接对 F1×端子清单 F1 + 10×f(q_path) + 5×说明文字 F1 + 10×电气渲染 F1。逐项保留精度，相加后保留四位小数；页首显示两位小数。阈值影响通过结论，连续 F1 项仍保留实测值。</p>{text_html}
<table><thead><tr><th>检查项</th><th>结果</th><th>问题数</th></tr></thead><tbody>{rows}</tbody></table>
<h2>未满足的检查项</h2><ul>{issues or '<li>全部检查项满足。</li>'}</ul>
<details><summary>已接受的差异（{len(accepted)} 项，不扣分）</summary><ul>{accepted_html or '<li>无额外差异。</li>'}</ul></details>{figures}
<details><summary>完整指标、阈值、输入哈希和命令日志</summary><pre>{escape(raw)}</pre></details></html>'''
    (output / "report.html").write_text(content, encoding="utf-8")
    lines = ["# 原理图几何相似评测报告", "", f"- 结论：{result_label}（按当前几何相似判据）", f"- 状态：{report['status']}", f"- KiCad：{report.get('environment', {}).get('observed_version', '未确认')}", f"- 诊断分：{score}（不替代全部必检项）", f"- 已接受差异：{len(accepted)} 项，不影响结论", "", "| 检查项 | 结果 | 问题数 |", "|---|---|---|"]
    lines += [f"| {LABELS.get(key, key)} | {'通过' if check['passed'] else '未通过'} | {len(check.get('issues', []))} |" for key, check in gates.items()]
    lines += ["", "| 评分项 | 实得分 | 满分 |", "|---|---:|---:|"]
    lines += [f"| {label} | {points[key]:.4f} | {weight} |" for key, (label, weight) in SCORE_LABELS.items() if key in points]
    config = report.get("config", {})
    if report.get('scoring'):
        lines += ['', '器件、端子位置、电气路径均按连续非线性函数 f(q)=[exp(-5√(1-q))-exp(-5)]/[1-exp(-5)] 计分。器件项包含等权的局部图形检查，笔画容差 0.254 mm；六项权重保持不变。']
    if report.get('input_policy'):
        lines += ['', 'CLI 必须为 KiCad 10.0.7；两个输入接受 10.0 系列，文件头仅写 10.0 即可；工作副本与原文件逐字节一致，不迁移、不升级、不重存。版本不符或证据不足直接拒绝，未评分不计为零分。']
    lines += ["", f"隐藏名称、类型、字段名及多单元组织不计分；非电气对象位置不计分。说明文字内容按字符 F1 连续计分（5 分），无二值通过门槛。纯电气图形 F1 门槛为 {config.get('minimum_render_f1', '—')}，最大墨迹距离容差为 {config.get('render_tolerance_mm', '—')} mm。"]
    if report.get("identical_inputs"):
        lines += ["", "自检样本：候选与参考字节相同，不代表模型逆向能力。"]
    lines += ["", "详细指标和证据见同目录 report.json 与可独立打开的 report.html。", ""]
    (output / "report.md").write_text("\n".join(lines), encoding="utf-8")
    # The readable layer adds presentation evidence only; metrics are unchanged.
    from .readable import write_readable_report
    write_readable_report(report, output)
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf8')
