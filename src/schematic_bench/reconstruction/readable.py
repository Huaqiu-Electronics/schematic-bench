"""Human-readable evidence and examples, without changing any scoring metric."""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import base64
import html
import json
from pathlib import Path
import re

from .compare import assignment


CSS = '''
:root{--ink:#14243b;--muted:#57677c;--line:#dce4ef;--blue:#245ac3;--red:#b72d38;--green:#117252}
*{box-sizing:border-box}body{margin:0;background:#f2f5fa;color:var(--ink);font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1360px;margin:auto;padding:28px 30px 60px}a{color:var(--blue)}header{background:#142c50;color:white;border-radius:20px;padding:28px 32px;margin-bottom:22px}
header p{color:#d4e2f6}h1{font-size:28px;line-height:1.4;margin:10px 0}h2{font-size:22px;margin:0 0 14px}h3{font-size:17px;margin:0 0 10px}
.eyebrow{font-size:13px;letter-spacing:.05em;color:#c6d9f6}.hero{display:flex;justify-content:space-between;gap:25px;align-items:center}.bigscore{font-size:48px;font-weight:750;white-space:nowrap}.bigscore small{font-size:17px;font-weight:400}
.badge{display:inline-block;background:#e8eef8;color:#25466f;border-radius:30px;padding:3px 12px;font-size:13px}.pass{color:var(--green)}.fail{color:var(--red)}.badge.pass{background:#dff5e9}.badge.fail{background:#fde8e8}
section,.card{background:white;border:1px solid var(--line);border-radius:15px;padding:24px;margin:18px 0}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}.grid .card{margin:0}.six{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.metric{padding:16px;background:#f5f8fc;border:1px solid var(--line);border-radius:10px}.metric strong{font-size:24px;display:block}.muted,small{color:var(--muted)}.callout{padding:12px 16px;border-left:4px solid var(--blue);background:#edf4ff;border-radius:4px}.warning{border-color:#c17c16;background:#fff5df}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:11px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{background:#f5f8fc}td.number,th.number{text-align:right;white-space:nowrap}.tablewrap{overflow-x:auto}
figure{margin:12px 0}figcaption{font-size:14px;color:var(--muted);margin:7px 0}img{max-width:100%;background:white;border:1px solid var(--line);border-radius:6px}img[data-zoom]{cursor:zoom-in}.preview{width:100%;height:410px;object-fit:contain}.crop{width:100%;max-height:400px;object-fit:contain}
details{margin:14px 0}summary{cursor:pointer;color:var(--blue);font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;background:#f2f5fa;padding:14px;border-radius:8px}code{font-size:.91em;background:#eef2f8;padding:2px 4px;border-radius:4px}li{margin:7px 0}.pill{display:inline-block;border-radius:6px;background:#edf2fa;margin:2px;padding:1px 6px;font:12px/1.7 ui-monospace,monospace}.removed{background:#fce7e7;color:#95252c}.added{background:#e0f1e7;color:#155b3c}
.diagram{width:100%;max-height:240px}.bar{height:7px;background:#e3eaf4;border-radius:4px;overflow:hidden}.bar span{display:block;height:100%;background:#3d77ce}.toolbar{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}button,select,input{font:inherit;padding:8px 12px;border:1px solid #bccbe0;border-radius:8px;background:white;color:var(--ink)}button{cursor:pointer}
dialog{border:0;border-radius:12px;padding:16px;max-width:96vw;max-height:95vh}dialog::backdrop{background:#0b193ccc}dialog img{display:block;max-width:90vw;max-height:82vh;object-fit:contain}dialog button{float:right}
@media(max-width:760px){main{padding:12px}header,section{padding:18px}.hero{display:block}.six{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.preview{height:300px}h1{font-size:23px}}
'''
ZOOM = '''<dialog id="viewer"><button id="close-viewer">关闭 ✕</button><p id="viewer-title"></p><img id="viewer-image" alt="放大图片"></dialog>
<script>document.querySelectorAll('[data-zoom]').forEach(img=>{img.tabIndex=0;const open=()=>{document.getElementById('viewer-image').src=img.src;document.getElementById('viewer-title').textContent=img.alt;document.getElementById('viewer').showModal()};img.addEventListener('click',open);img.addEventListener('keydown',e=>{if(e.key==='Enter')open()})});document.getElementById('close-viewer').onclick=()=>document.getElementById('viewer').close();</script>'''


def esc(value):
    return html.escape(str(value))


def image_uri(path):
    path = Path(path)
    mime = 'image/jpeg' if path.suffix.lower() in {'.jpg', '.jpeg'} else 'image/png'
    return f'data:{mime};base64,' + base64.b64encode(path.read_bytes()).decode('ascii')


def image_figure(path, caption, *, crop=False):
    if not path or not Path(path).is_file():
        return ''
    return f'<figure><img class="{"crop" if crop else "preview"}" data-zoom src="{image_uri(path)}" alt="{esc(caption)}"><figcaption>{esc(caption)} · 点击放大</figcaption></figure>'


def pin_label(pin):
    return str(pin).replace('.@port:', ' · 几何端子').replace('.name:', ' · 名称 ')


def pins_html(pins, kind=''):
    return ''.join(f'<span class="pill {kind}">{esc(pin_label(p))}</span>' for p in pins) or '<span class="muted">无</span>'


def named_differences(topology):
    item = next((i for i in topology.get('issues', []) if i['code'] == 'named_nets'), {})
    a, b = item.get('reference', {}), item.get('candidate', {})
    changed, same = [], []
    for name in sorted(a.keys() | b.keys()):
        aa, bb = set(a.get(name, [])), set(b.get(name, []))
        row = {'name': name, 'reference': sorted(aa), 'candidate': sorted(bb), 'removed': sorted(aa-bb), 'added': sorted(bb-aa), 'common': sorted(aa & bb)}
        (same if aa == bb else changed).append(row)
    return changed, same


def partition_differences(topology):
    item = next((i for i in topology.get('issues', []) if i['code'] == 'net_partition'), {})
    aa, bb = list(map(set, item.get('missing_nets', []))), list(map(set, item.get('unexpected_nets', [])))
    rows, used_a, used_b = [], set(), set()
    for i, j in assignment([[-len(a & b) - len(a & b) / max(1, len(a | b)) for b in bb] for a in aa]):
        if not aa[i] & bb[j]:
            continue
        used_a.add(i); used_b.add(j)
        rows.append({'reference': sorted(aa[i]), 'candidate': sorted(bb[j]), 'removed': sorted(aa[i]-bb[j]), 'added': sorted(bb[j]-aa[i]), 'common': sorted(aa[i]&bb[j])})
    rows.extend({'reference': sorted(a), 'candidate': [], 'removed': sorted(a), 'added': [], 'common': []} for i, a in enumerate(aa) if i not in used_a)
    rows.extend({'reference': [], 'candidate': sorted(b), 'removed': [], 'added': sorted(b), 'common': []} for j, b in enumerate(bb) if j not in used_b)
    return rows


def connection_diagram(row):
    """A logical membership example, explicitly not a picture of wire routing."""
    parts = ['<svg class="diagram" viewBox="0 0 900 210" role="img" aria-label="一个实际网络成员差异的逻辑示意">']
    for y, title, key, different in [(45, '参考', 'reference', set(row['removed'])), (145, '候选', 'candidate', set(row['added']))]:
        pins = row[key][:4]
        label = title + ' · ' + row.get('name', '同一组电气连接')
        parts.append(f'<text x="12" y="{y-21}" font-size="15" fill="#25466f">{esc(label)}</text>')
        if not pins:
            parts.append(f'<text x="20" y="{y+25}" font-size="16">未找到对应连接组</text>')
        for i, pin in enumerate(pins):
            x = 15 + i * 218
            if i: parts.append(f'<line x1="{x-43}" y1="{y+20}" x2="{x}" y2="{y+20}" stroke="#6684ab" stroke-width="3"/>')
            color = '#fde6e8' if pin in different else '#eaf1fb'
            parts.append(f'<rect x="{x}" y="{y}" width="175" height="40" rx="8" fill="{color}" stroke="#bacbe2"/><text x="{x+10}" y="{y+26}" font-size="15">{esc(pin_label(pin))}</text>')
    return ''.join(parts) + '</svg><p class="muted">以上为报告数据生成的电气关系示意，不表示导线的实际走向。</p>'


def topology_html(report):
    topology = report.get('checks', {}).get('topology', {})
    if not topology:
        return '<p>尚未完成网表比较，不能据此判断候选连接对错。</p>'
    changed, same = named_differences(topology)
    partitions = partition_differences(topology)
    text = f'<p>参考 {topology["reference_nets"]} 个网络，候选 {topology["candidate_nets"]} 个网络。连接对 F1 为 <b>{topology["pair_f1"]:.4%}</b>；多连 {topology["false_connected_pairs"]} 对，少连 {topology["missing_connected_pairs"]} 对。</p>'
    text += '<p class="muted">“一对”指两个端子是否属于同一网络；它不是导线段数。同一处端子接错可能影响多对关系。</p>'
    if topology.get('passed'):
        return text + '<p class="callout">网络分组、端子集合及可见命名网络均通过当前检查。</p>'
    text += '<h3>命名网络：只列有差异的项</h3><p><code>named_nets</code> 检查网络名称及其成员。名称相同而接入端子改变，也会触发；下表的红色/绿色仅表示成员移出/移入。</p>'
    if changed:
        text += '<div class="tablewrap"><table><tr><th>网络名</th><th>仅参考存在的成员</th><th>仅候选存在的成员</th><th>保持相同的成员</th></tr>'
        for row in changed:
            text += f'<tr><td><b>{esc(row["name"])}</b></td><td>{pins_html(row["removed"],"removed")}</td><td>{pins_html(row["added"],"added")}</td><td>{pins_html(row["common"])}</td></tr>'
        text += '</table></div>'
        example = min(changed, key=lambda r: (not (r['reference'] and r['candidate']), max(len(r['reference']),len(r['candidate'])), r['name']))
        text += '<h3>实际示例：读懂其中一项</h3>' + connection_diagram(example)
        text += f'<p>例如 <b>{esc(example["name"])}</b>：参考中有 {pins_html(example["removed"],"removed")}，候选中变为 {pins_html(example["added"],"added")}；相同成员为 {pins_html(example["common"])}。</p>'
    else:
        text += '<p>没有命名网络差异；本次连接异常来自其他检查。</p>'
    if same:
        example = next((r for r in same if r['name'] == 'SERIAL_TX'), same[0])
        text += f'<p class="callout">另有 {len(same)} 个命名网络完全一致，不是异常。例如 <b>{esc(example["name"])}</b>：两边均为 {pins_html(example["reference"])}。完整原始 JSON 保留全量清单，不能把全量清单视为错误清单。</p>'
    text += '<h3>网络分组：忽略名称仍然有何不同？</h3><p><code>net_partition</code> 比较哪些端子连在一起。某个组未完整复现不表示整条网络被删除；可能只是一个成员被替换。下表按共有成员对差异组进行阅读配对，此配对只用于展示，不影响评分。</p>'
    if partitions:
        text += '<details open><summary>网络分组差异示例与明细</summary><div class="tablewrap"><table><tr><th>组</th><th>参考中的成员变化</th><th>候选中的成员变化</th><th>共有成员数</th></tr>'
        for i, row in enumerate(partitions, 1):
            text += f'<tr><td>{i}</td><td>{pins_html(row["removed"],"removed")}</td><td>{pins_html(row["added"],"added")}</td><td>{len(row["common"])}</td></tr>'
        text += '</table></div></details>'
        if not changed: text += connection_diagram(min(partitions, key=lambda r: len(r['reference'])+len(r['candidate'])))
    else:
        text += '<p>网络分组本身一致。</p>'
    for key, label in [('missing_endpoints','候选缺少的端子'), ('extra_endpoints','候选多出的端子')]:
        if topology.get(key): text += f'<p>{label}：{pins_html(topology[key])}</p>'
    if 'endpoint_inventory_f1' in topology:
        text += f'<p>端子清单 F1：{topology["endpoint_inventory_f1"]:.4%}。重复或跨网络的候选端子按未匹配的独立出现项保留，不猜测其网络归属。</p>'
        for item in topology['issues']:
            if item['code']=='ambiguous_candidate_endpoints':
                text+='<p class="callout warning">候选端子身份冲突：'+esc('、'.join(item['endpoints']))+'。测试不通过，但继续连续计分。</p>'
        text += '<p class="callout">电气连接实得分为 <b>35 × 连接对 F1 × 端子清单 F1</b>。名称与网络分组提示不分别重复扣分；必检结论与连续分数分别保留。</p>'
    else:
        text += '<p class="callout">历史连接实得分为 35 × 连接对 F1；严格连接检查仍单独决定通过结论。</p>'
    return text


def _raster_preview(pdf_path, target, dpi=145):
    import cv2
    import numpy as np
    import pymupdf
    with pymupdf.open(pdf_path) as document:
        pix = document[0].get_pixmap(matrix=pymupdf.Matrix(dpi/72,dpi/72), colorspace=pymupdf.csGRAY, alpha=False)
        data = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height,pix.width)
        yy,xx = np.where(data < 230)
        if len(xx): data = data[max(0,int(yy.min())-24):int(yy.max())+25,max(0,int(xx.min())-24):int(xx.max())+25]
        cv2.imwrite(str(target), data)


def _component_bounds(document, ref):
    from .document import placed_pin_geometry, visible_property
    points = []
    for symbol in document.symbols:
        if symbol.ref != ref: continue
        points.append(symbol.at)
        points.extend(q for p in symbol.pins for q in placed_pin_geometry(symbol,p))
        for prop in symbol.properties.values():
            if visible_property(prop):
                from .sexpr import child
                at = child(prop,'at')
                if at: points.append((float(at[1]),float(at[2])))
    if not points: return None
    return [min(p[0] for p in points)-20,min(p[1] for p in points)-20,max(p[0] for p in points)+20,max(p[1] for p in points)+20]


def _crop_component(document, pdf_path, ref, target):
    import pymupdf
    bounds = _component_bounds(document,ref)
    if bounds is None: return False
    with pymupdf.open(pdf_path) as pdf:
        page = pdf[0]
        rect = pymupdf.Rect(*(v*72/25.4 for v in bounds)) & page.rect
        if rect.is_empty: return False
        # Include whole visible words touching the crop, so a power label or
        # long part number is not sliced halfway through by the preview edge.
        initial = pymupdf.Rect(rect)
        for word in page.get_text('words'):
            box = pymupdf.Rect(word[:4])
            if initial.intersects(box): rect |= box
        rect = (rect + (-4,-4,4,4)) & page.rect
        page.get_pixmap(matrix=pymupdf.Matrix(3,3),clip=rect,alpha=False).save(target)
    return True


def prepare_pictures(report, output):
    """Presentation-only crops; these are never fed back into metrics."""
    render = report.get('checks',{}).get('render',{})
    # Each evaluation has a distinct immutable run: never reuse pictures from
    # an older candidate that happened to be written to the same report folder.
    folder = output / 'evidence' / Path(report.get('artifacts_directory','presentation')).name
    folder.mkdir(parents=True,exist_ok=True)
    pictures = {'full': {}, 'local': []}
    for role in ('reference','candidate'):
        pdf = render.get('full_'+role+'_pdf')
        if not pdf:
            normalized = report.get('normalized_inputs',{}).get(role,{}).get('path')
            if normalized: pdf = str(Path(normalized).with_name('render.pdf'))
        if pdf and Path(pdf).is_file():
            target = folder / (role+'-full.png')
            if not target.is_file(): _raster_preview(pdf,target)
            pictures['full'][role] = str(target)
    normalized = report.get('normalized_inputs',{})
    if len(pictures['full']) < 2 or len(normalized)<2: return pictures
    changed, _ = named_differences(report['checks'].get('topology',{}))
    ranks = Counter()
    for row in changed:
        ranks.update(p.split('.',1)[0] for p in row['removed']+row['added'])
    for item in report['checks'].get('native',{}).get('issues',[]):
        m = re.match(r'([A-Za-z]+\d+)',item['message'])
        if m: ranks[m[1]] += 3
    for item in report['checks'].get('symbol_layout',{}).get('issues',[]):
        m = re.match(r'([A-Za-z]+\d+)',item['message'])
        if m: ranks[m[1]] += 1
    if not ranks:
        pins = report['checks'].get('native',{}).get('pin_correspondence',[])
        ranks.update(p['reference_ref'] for p in pins)
    from .document import Document
    docs = {role: Document.read(Path(normalized[role]['path']),allow_duplicate_identities=role=='candidate') for role in ('reference','candidate')}
    for index,(ref,_) in enumerate(ranks.most_common(3)):
        row = {'ref':ref}
        for role in ('reference','candidate'):
            target = folder/f'example-{index+1}-{role}.png'
            pdf = render.get('full_'+role+'_pdf') or str(Path(normalized[role]['path']).with_name('render.pdf'))
            if target.is_file() or _crop_component(docs[role],pdf,ref,target): row[role] = str(target)
        if 'reference' in row and 'candidate' in row: pictures['local'].append(row)
    return pictures


def native_html(report):
    check = report.get('checks',{}).get('native',{})
    if not check: return '<p>未完成器件检查。</p>'
    text = f'<p>参考 {check.get("reference_components","—")} 个物理器件，候选 {check.get("candidate_components","—")} 个；按图片可见信息匹配。隐藏字段及单元组织不参与评分。</p>'
    if not check.get('issues'): return text+'<p class="pass">可见器件与核心参数检查通过。</p>'
    text += '<div class="tablewrap"><table><tr><th>问题</th><th>参考要求</th><th>候选情况</th></tr>'
    labels = {'visible_value':'可见数值/型号未复现','visible_reference':'可见位号未绘制','missing_component':'缺少器件','extra_component':'多出器件','duplicate_component':'重复器件身份','duplicate_pin':'重复引脚身份','missing_visible_pin':'缺少可见端子身份','extra_visible_pin':'多出可见端子','local_symbol_shape':'局部符号图形差异'}
    for item in check['issues']:
        reference, candidate = item.get('reference',item.get('reference_count','—')), item.get('candidate',item.get('candidate_count','—'))
        if isinstance(candidate,list):
            candidate = max(candidate,key=lambda s:SequenceMatcher(None,str(reference),str(s)).ratio(),default='未找到')
            candidate = '同器件最接近的可见文字：'+str(candidate)
        text += f'<tr><td>{esc(labels.get(item["code"],item["code"]))}<br><small>{esc(item["message"])}</small></td><td>{esc(reference)}</td><td>{esc(candidate)}</td></tr>'
    rule='本项按器件等权汇总可见参数、端子身份和局部符号图形的质量，再使用陡降的连续非线性函数计分。单处差异不会直接将整项归零。' if report.get('scoring') else '此评分项采用既有二值规则：任一核心差异会使本项 25 分归零。'
    return text+'</table></div><p class="muted">'+rule+'说明文字的连续 5 分另行计算。</p>'


def local_shapes_html(report):
    native=report.get('checks',{}).get('native',{})
    shapes=native.get('local_shapes',{})
    if not shapes:return ''
    text='<h3>逐器件的局部图形检查</h3><p>每个器件等权检查符号主体、极性笔画和周围导线短段，不使用全图平均掩盖小器件错误。只消除该器件的平移；不单独旋转、缩放或形变。位置另项评分，文字与装饰不参与局部图形分。</p>'
    text+='<p>局部笔画容差 <b>0.254 mm</b>，必检 F1 ≥ 90%。图形与参数质量取较低值作为该器件质量；再按 q = 1 − RMS(1 − 器件质量) 汇总。</p><table><tr><th>器件</th><th>可见参数/端子质量</th><th>局部图形 F1</th><th>器件综合质量</th></tr>'
    for item in sorted(native.get('component_quality',[]),key=lambda r:r['quality']):
        text+=f'<tr><td>{esc(item["ref"])}</td><td>{item.get("semantic_quality",0):.6f}</td><td>{item.get("shape_quality",0):.6f}</td><td>{item["quality"]:.6f}</td></tr>'
    text+='</table><h3>局部计分图片示例</h3>'
    for item in sorted(shapes.values(),key=lambda r:r['foreground_f1'])[:4]:
        text+=f'<h3>{esc(item["ref"])} · 局部 F1 {item["foreground_f1"]:.3%}</h3><div class="grid">'
        text+=image_figure(item['artifacts']['reference'],'参考 · 局部电气图形 '+item['ref'],crop=True)
        text+=image_figure(item['artifacts']['candidate'],'候选 · 局部电气图形 '+item['ref'],crop=True)
        text+='</div>'
    return text


def nonlinear_html(report):
    scoring=report.get('scoring')
    if not scoring:return ''
    text='<section><h2>连续非线性评分：不再整项归零</h2><p>器件与核心参数、电气端子位置、电气路径三个项目先得到原始质量 q∈[0,1]，再乘以下方非线性系数。六项权重保持 25/15/35/10/5/10；连接使用连接对 F1 与端子清单 F1 的乘积，说明文字和全图渲染仍使用各自 F1。</p>'
    text+='<p><code>f(q) = [exp(−5√(1−q)) − exp(−5)] / [1−exp(−5)]</code></p><table><tr><th>原始质量 q</th><th>非线性得分比例</th><th>以 25 分项目为例</th></tr>'
    for q,f in scoring['curve_examples'].items():text+=f'<tr><td>{float(q):.3%}</td><td>{f:.3%}</td><td>{25*f:.4f}</td></tr>'
    text+='</table><p>100% 质量得满分，质量略降时评分迅速下降，但全过程连续；0 质量得 0 分。公式在比较模型结果前固定，同一规则用于全部候选，模型名称不参与评分。</p></section>'
    return text


def geometry_html(report):
    checks = report.get('checks',{})
    layout, graphics, render = (checks.get(k,{}) for k in ('symbol_layout','graphics','render'))
    text = '<p>只检查电气端子、路径和符号外形。非电气对象的位置不参与评分。</p>'
    if layout:
        text += f'<p>电气端子最大误差 <b>{layout["maximum_electrical_terminal_error_mm"]:.4f} mm</b>，允许 ≤ {layout["tolerance_mm"]} mm。</p>'
        if layout.get('issues'):
            text += '<div class="tablewrap"><table><tr><th>端子</th><th>最大误差/mm</th><th>参考坐标/mm</th><th>配准后候选坐标/mm</th></tr>'
            for item in layout['issues']:
                coords=lambda key: '；'.join(f'({p[0]:.3f}, {p[1]:.3f})' for p in item.get(key,[]))
                text += f'<tr><td>{esc(pin_label(item["message"].split(": drawn")[0]))}</td><td>{item.get("maximum_error_mm",0):.4f}</td><td>{esc(coords("reference_positions_mm"))}</td><td>{esc(coords("candidate_positions_mm"))}</td></tr>'
            text += '</table></div>'
    if graphics.get('paths'):
        text += '<h3>电气路径</h3><table><tr><th>路径</th><th>参考 → 候选最大距离/mm</th><th>候选 → 参考最大距离/mm</th></tr>'
        for name, path in graphics['paths'].items():
            mm=lambda direction:'无对应路径' if direction['maximum_mm'] is None else f'{direction["maximum_mm"]:.4f}'
            text += f'<tr><td>{esc({"wire":"导线与引脚笔画","bus":"总线"}.get(name,name))}</td><td>{mm(path["reference_to_candidate"])}</td><td>{mm(path["candidate_to_reference"])}</td></tr>'
        text += '</table><p class="muted">路径按双向最大距离检查，不要求线段分段相同；no-connect 另有原生对象检查。</p>'
    if render:
        distance = render.get('maximum_ink_distance_mm')
        distance_text = f'{distance:.4f} mm' if distance is not None else '无法计算'
        text += f'<h3>纯电气图形渲染</h3><p>前景 F1 <b>{render["foreground_f1"]:.4%}</b>（要求 ≥ {render["minimum_f1"]:.0%}）；最大墨迹距离 <b>{distance_text}</b>（要求 ≤ {render["tolerance_mm"]} mm）。两项必须同时满足。</p>'
        if render['foreground_f1']>=render['minimum_f1'] and not render.get('passed'):
            text += '<p class="callout warning">整体前景 F1 达标，但仍存在超过最大距离的局部差异或其他渲染问题，所以渲染必检项未通过；连续渲染分仍按实测 F1 计算。</p>'
    return text


def text_html(report):
    item = report.get('checks',{}).get('graphics',{}).get('annotations',{})
    if not item: return '<p>未完成文字内容比较。</p>'
    text = f'<p>字符 F1 <b>{item["character_f1"]:.4%}</b>，实得 <b>{5*item["character_f1"]:.4f} / 5</b>。忽略位置、换行、对象拆分及词序；错字、漏字和多字按字符重合连续计算。</p>'
    text += f'<p>参考字符数 A={item["reference_characters"]}，候选 B={item["candidate_characters"]}；匹配 M={item["exact_matched_characters"]+item["fuzzy_matched_characters"]}。F1 = 2M/(A+B)；两边均为空时为 1。</p>'
    aa,bb=Counter(item['reference_unmatched_tokens']),Counter(item['candidate_unmatched_tokens'])
    rows=[]
    for pair in item['token_correspondence']:
        a,b=pair['reference'],pair['candidate']; aa[a]-=1;bb[b]-=1
        rows.append((a,b,pair['matched_characters']))
    rows.extend((a,'缺少',0) for a,n in aa.items() for _ in range(max(0,n)))
    rows.extend(('无对应文字',b,0) for b,n in bb.items() for _ in range(max(0,n)))
    if rows:
        text += '<h3>本样本的实际文字示例</h3><table><tr><th>参考</th><th>候选</th><th>匹配字符数</th></tr>'
        for a,b,n in rows[:16]: text += f'<tr><td>{esc(a)}</td><td>{esc(b)}</td><td>{n}</td></tr>'
        text += '</table><p class="muted">最多展示 16 个示例；未精确匹配的词仍可能获得部分字符分。核心数值/型号、位号及已检查的可见引脚编号不在这里重复计分。</p>'
    else: text += '<p class="pass">说明文字内容清单一致。</p>'
    return text


def score_reason(key, report):
    checks=report.get('checks',{})
    if report.get('scoring') and key in {'native','electrical_positions','electrical_paths'}:
        check=checks.get({'native':'native','electrical_positions':'symbol_layout','electrical_paths':'graphics'}[key],{})
        weight={'native':25,'electrical_positions':15,'electrical_paths':10}[key]
        return f'{weight} × f(q)，原始 q={check.get("quality",0):.6f}，非线性比例={check.get("score_ratio",0):.6f}。'
    if key=='native': return '通过得 25 分；任一可见核心差异则本项为 0。'
    if key=='electrical_positions': return '全部已匹配电气端子均在容差内得 15 分，否则为 0。'
    if key=='connectivity':
        topology=checks.get('topology',{})
        return f'35 × 连接对 F1 {topology.get("pair_f1",0):.6f} × 端子清单 F1 {topology.get("endpoint_inventory_f1",1):.6f}；身份冲突按未匹配出现项保留。'
    if key=='electrical_paths': return '电气路径及 no-connect 检查全部通过得 10 分，否则为 0。'
    if key=='annotation_text': return f'5 × {checks.get("graphics",{}).get("annotation_similarity",0):.6f}，连续计分。'
    return f'10 × {checks.get("render",{}).get("foreground_f1",0):.6f}，连续计分；通过结论另看阈值。'


def invalid_examples(report):
    status=report.get('status','')
    if status not in {'invalid_reference','invalid_candidate'}: return ''
    role=status.removeprefix('invalid_')
    label='参考真值' if role=='reference' else '候选结果'
    issues=report.get('checks',{}).get('file_validity',{}).get('issues',[])
    text=f'<h3>{label}为什么无法评价？</h3>'
    for item in issues:
        if item.get('endpoints'):
            text+='<p class="callout warning">'+esc(label)+'中的 '+pins_html(item['endpoints'])+' 被导出到多个互不相连的网络。同一个端子无法同时归属不同网络，所以没有可用的连接分区。</p>'
        else: text+='<p class="callout warning">'+esc(item['message'])+'</p>'
    source=report.get('inputs',{}).get(role,{}).get('path')
    if source and any('Duplicate reference/unit/style' in i['message'] for i in issues):
        from .sexpr import child,children,loads,value
        root=loads(Path(source).read_text(encoding='utf-8-sig'))
        groups={}
        for symbol in children(root,'symbol'):
            reference=next((str(p[2]) for p in children(symbol,'property') if p[1]=='Reference'),'无位号')
            key=(reference,str(value(symbol,'unit',1)),str(value(symbol,'convert',1)))
            groups.setdefault(key,[]).append(str(child(symbol,'at',[])[1:]))
        duplicates=[(key,positions) for key,positions in groups.items() if len(positions)>1]
        text+='<p>实际重复记录示例：同一位号、单元及样式出现在多处位置，当前单页评价器无法给它们唯一身份。</p><table><tr><th>位号 / 单元 / 样式</th><th>出现次数</th><th>原文件位置记录</th></tr>'
        for key,positions in duplicates[:8]: text+=f'<tr><td>{esc(" / ".join(key))}</td><td>{len(positions)}</td><td>{esc("；".join(positions))}</td></tr>'
        text+='</table><p class="muted">报告保留原文件并展示歧义，没有自动改位号、删除器件或猜测哪套项目实例为真值。</p>'
    return text


def write_readable_report(report, output):
    from .report import LABELS,SCORE_LABELS
    pictures = prepare_pictures(report,output)
    report['presentation']={'revision':'2026-11-23-readable-evidence','pictures':pictures,'metrics_unchanged':True}
    context=report.get('batch_context',{})
    candidate=Path(report.get('inputs',{}).get('candidate',{}).get('path','候选文件'))
    title=context.get('group','')+' / '+candidate.stem
    score=report.get('diagnostic_score')
    score_text=f'{score:.2f}' if score is not None else '未评分'
    outcome=report.get('match_label','评价未完成') if score is not None else '无法完成评价'
    cls='pass' if report.get('passed') else 'fail'
    version=report.get('environment',{}).get('required_version','10.0.7')
    policy_label=report.get('policy','v5').rsplit('-',1)[-1]
    body=f'<header><div class="eyebrow">单页原理图重建评测 · {policy_label} · KiCad {esc(version)}</div><div class="hero"><div><h1>{esc(title)}</h1><span class="badge {cls}">{esc(outcome)}</span><p>看分数、看实际连接，再看图片中的局部差异。</p></div><div class="bigscore">{score_text}<small>{" / 100" if score is not None else ""}</small></div></div></header>'
    if context.get('summary_href'): body='<p><a href="'+esc(context['summary_href'])+'">← 返回全部结果总览</a></p>'+body
    body+='<section><h2>先看结论与分数</h2>'
    if score is None:
        body+='<p class="callout warning">本文件没有可用分数。工具或真值错误不会记作候选 0 分，也不参与已评分样本均分；但会在总览中计入“无法评价”。</p>'
        body+=invalid_examples(report)
    elif report['passed']:
        body+='<p class="callout">全部必检项通过，按当前指标判为“完全吻合”。说明文字使用连续分，因此通过不一定等于 100 分。</p>'
    else:
        failed=[LABELS.get(k,k) for k,c in report['checks'].items() if not c['passed']]
        body+='<p class="callout warning">未通过的必检项：'+esc('、'.join(failed))+'。分数表示符合程度，不能覆盖必检项结论。</p>'
    if report.get('identical_inputs'): body+='<p class="callout warning">候选与参考文件字节相同；这是链路自检，不代表模型重建能力。</p>'
    if score is not None:
        body+='<div class="tablewrap"><table><tr><th>评分项</th><th class="number">实得/满分</th><th class="number">扣分</th><th>如何计算</th></tr>'
        for key,(label,weight) in SCORE_LABELS.items():
            points=report['score_breakdown'][key]
            body+=f'<tr><td>{esc(label)}</td><td class="number">{points:.4f} / {weight}</td><td class="number">{weight-points:.4f}</td><td>{esc(score_reason(key,report))}</td></tr>'
        body+=f'<tr><th>合计</th><th class="number">{score:.4f} / 100</th><th class="number">{100-score:.4f}</th><td>保留原始精度相加，再取四位小数。</td></tr></table></div>'
    body+='</section>'+nonlinear_html(report)+'<section><h2>图片对照：完整原理图</h2><p class="muted">保留文字，便于阅读。此处预览不参与评分；局部计分图在器件检查中单独展示。</p><div class="grid">'
    for role,label in [('reference','参考真值 · 含文字'),('candidate','逆向结果 · 含文字')]:
        if role in pictures['full']: body+=image_figure(pictures['full'][role],label)
    body+='</div>'
    source=report.get('inputs',{}).get('source_image',{}).get('path')
    if source and Path(source).is_file():
        body+='<details'+(' open' if not pictures['full'] else '')+'><summary>原始输入图片（图片阅读上下文）</summary>'+image_figure(source,'任务输入图片；实际判分基于参考与候选 CAD')+'</details>'
    body+='</section>'
    if pictures['local']:
        body+='<section><h2>局部图片示例：查看具体器件</h2><p class="muted">自动优先选择涉及较多差异的器件；无差异时展示端子较多的匹配器件。两图分别围绕同一位号裁切，适合检查文字及端子编号；位置误差请以下方配准坐标表为准。</p>'
        for row in pictures['local']:
            body+='<h3>'+esc(row['ref'])+'</h3><div class="grid">'+image_figure(row['reference'],'参考 · '+row['ref'],crop=True)+image_figure(row['candidate'],'候选 · '+row['ref'],crop=True)+'</div>'
        body+='</section>'
    body+='<section id="connections"><h2>电气连接：哪里不同，意味着什么？</h2>'+topology_html(report)+'</section>'
    body+='<section><h2>器件、可见核心参数与局部形状</h2>'+native_html(report)+local_shapes_html(report)+'</section>'
    body+='<section><h2>电气位置、路径与渲染</h2>'+geometry_html(report)
    artifacts=report.get('checks',{}).get('render',{}).get('artifacts',{})
    if artifacts:
        body+='<details open><summary>用于评分的纯电气图形与差异叠加</summary><p class="muted">文字与非电气装饰已移除。红色为参考中未被容差覆盖的部分，绿色为候选中未被容差覆盖的部分；没有颜色标记不代表端子身份和连接一定正确。</p><div class="grid">'
        for role,label in [('reference','参考 · 纯电气图形'),('candidate','候选 · 纯电气图形')]: body+=image_figure(artifacts.get(role),label)
        body+='</div>'+image_figure(artifacts.get('overlay'),'配准后的几何差异叠加')+'</details>'
    body+='</section><section><h2>说明文字：连续分与实际示例</h2>'+text_html(report)+'</section>'
    body+='<section><h2>检查状态与原始证据</h2><p><code>J3.2</code> 表示 J3 的 2 号引脚；“几何端子 2”是评价器内部的空间对应标签，不是图片中未显示的原生引脚编号。</p><table><tr><th>必检项</th><th>结果</th><th>差异记录数</th></tr>'
    for key,check in report.get('checks',{}).items():
        body+=f'<tr><td>{esc(LABELS.get(key,key))}</td><td class="{"pass" if check["passed"] else "fail"}">{"通过" if check["passed"] else "未通过"}</td><td>{len(check.get("issues",[]))}</td></tr>'
    body+='</table><p class="muted">差异记录数不等于独立故障数：同一端子错误可以同时影响端子位置、网络分组和命名网络检查。</p>'
    for key,check in report.get('checks',{}).items():
        if check.get('issues'):
            body+='<details><summary>'+esc(LABELS.get(key,key))+'：原始差异证据</summary><pre>'+esc(json.dumps(check['issues'],ensure_ascii=False,indent=2))+'</pre></details>'
    body+='<details><summary>当前指标说明及已排除内容</summary><p>隐藏名称/编号、UUID、字段存储方式、引脚电气类型和多单元组织不计分；非电气对象位置不计分。允许一次全局等比缩放和平移，电气几何容差 2.54 mm；纯电气前景 F1 ≥ 0.9，且最大墨迹距离 ≤ 2.54 mm。说明文字按字符 F1 连续计算 5 分。ERC 仅诊断，不作为重建扣分项。</p></details>'
    body+='<p><a href="report.json">下载机器可读 JSON：完整指标、输入哈希与命令日志</a></p></section>'
    (output/'report.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(title)+' · 检查报告</title><style>'+CSS+'</style><main>'+body+'</main>'+ZOOM+'</html>',encoding='utf8')
