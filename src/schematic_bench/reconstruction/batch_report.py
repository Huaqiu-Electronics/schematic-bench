"""An offline HTML dashboard and per-file illustrated inspection reports."""

from __future__ import annotations

from collections import defaultdict
import json
import os
import re
from pathlib import Path
from statistics import mean

from .readable import CSS, ZOOM, connection_diagram, esc, image_figure, named_differences
from .report import LABELS, SCORE_LABELS, write_report


STATUS = {'pass':'完全吻合','fail':'未通过必检','invalid_reference':'真值不可评价','invalid_candidate':'候选无效','evaluation_error':'评价器错误','environment_error':'环境错误'}


def brief(report):
    status=report['status']
    if status not in {'pass','fail'}:
        issues=report.get('checks',{}).get('file_validity',{}).get('issues',[])
        if issues:
            item=issues[0]
            side='真值' if status=='invalid_reference' else '候选'
            if item.get('endpoints'): return side+'端子 '+', '.join(item['endpoints'])+' 被导出到多个网络，无法唯一分组'
            match=re.search(r"Duplicate reference/unit/style: \('([^']+)'",item['message'])
            if match: return side+'中的 '+match[1]+' 存在重复器件身份，当前检查无法唯一识别'
        return issues[0]['message'] if issues else STATUS.get(status,status)
    if report['passed']:
        return '全部必检项通过'+('；说明文字仍有少量差异' if report.get('score_breakdown',{}).get('annotation_text',5)<5 else '')
    counts=[]
    for key,label in [('native','器件/参数'),('symbol_layout','端子位置'),('topology','电气连接'),('graphics','电气路径'),('render','局部图形')]:
        if key in report['checks'] and not report['checks'][key]['passed']: counts.append(label)
    return '、'.join(counts)+'有差异'


def group_statistics(results):
    groups=defaultdict(list)
    for row in results: groups[row['group']].append(row)
    eligible_sets=[{r['name'] for r in rows if r.get('score') is not None} for rows in groups.values()]
    common=set.intersection(*eligible_sets) if eligible_sets else set()
    statistics={}
    for group,rows in groups.items():
        scored=[r for r in rows if r.get('score') is not None]
        common_scores=[r['score'] for r in scored if r['name'] in common]
        statistics[group]={'total':len(rows),'scored':len(scored),'passed':sum(r['passed'] for r in rows),
                           'failed':sum(r['status']=='fail' for r in rows),'invalid_reference':sum(r['status']=='invalid_reference' for r in rows),
                           'invalid_candidate':sum(r['status']=='invalid_candidate' for r in rows),
                           'evaluation_errors':sum(r['status'] in {'evaluation_error','environment_error'} for r in rows),
                           'scored_mean':round(mean(r['score'] for r in scored),4) if scored else None,
                           'common_scored_count':len(common_scores),'common_scored_mean':round(mean(common_scores),4) if common_scores else None}
    return statistics,sorted(common)


def write_common_comparison(summary,output):
    """Compare only common, fully scored cases; do not turn errors into zeros."""
    models=sorted(summary['group_statistics'])
    names=summary['common_scored_samples']
    rows=[]
    for name in names:
        entries=[next(r for r in summary['results'] if r['group']==model and r['name']==name) for model in models]
        best=max(r['score'] for r in entries)
        rows.append({'sample':entries[0]['sample'],'name':name,'scores':{r['group']:r['score'] for r in entries},
                     'leaders':[r['group'] for r in entries if abs(r['score']-best)<.00005]})
    body='<header><div class="eyebrow">共同有效样本 · KiCad 10.0.7 · v7 非线性评分</div><h1>sol / kimi 共同样本验证</h1><p>六项权重保持不变；三个二值项改为连续非线性分，器件项加入逐器件局部图形检查。</p></header>'
    body+='<p><a href="summary.html">查看全部候选与无法评价的记录</a> · <a href="scoring-freeze.json">查看固定公式及实现修正记录</a></p>'
    body+='<section><h2>筛选条件与直接对照</h2><p>仅纳入两个目录都存在、真值可用、两份候选均能完成完整评分的样本。“可评分”不表示还原已经完全正确。本轮共同样本为 '+esc('、'.join(r['sample'] for r in rows))+'。</p><table><tr><th>样本</th>'
    for model in models:body+='<th>'+esc(model)+'</th>'
    body+='<th>总分比较</th></tr>'
    for row in rows:
        body+='<tr><td>'+esc(row['sample'])+'</td>'
        for model in models:
            entry=next(r for r in summary['results'] if r['name']==row['name'] and r['group']==model)
            href=Path(entry['report']).relative_to(output).as_posix()
            body+=f'<td><a href="{esc(href)}"><b>{entry["score"]:.4f}</b> · 图文报告</a></td>'
        if len(row['leaders'])>1:result='同分'
        elif len(models)==2:result=f'{row["leaders"][0]} 高 {abs(row["scores"][models[0]]-row["scores"][models[1]]):.4f} 分'
        else:result='最高：'+row['leaders'][0]
        body+='<td>'+esc(result)+'</td></tr>'
    body+='<tr><th>共同样本均分</th>'
    for model in models:
        score=sum(r['scores'][model] for r in rows)/len(rows) if rows else 0
        body+=f'<th>{score:.4f}</th>'
    body+='<td>相同样本集合</td></tr></table>'
    if len(models)==2:
        a,b=models
        wins_a=sum(r['leaders']==[a] for r in rows);wins_b=sum(r['leaders']==[b] for r in rows);ties=len(rows)-wins_a-wins_b
        body+=f'<p class="callout">{esc(a)}：{wins_a} 项更高；{esc(b)}：{wins_b} 项更高；{ties} 项同分。相同的可观察质量允许同分，不按模型名称改变分数。</p>'
    body+='<p class="muted">这是开发期验证，人工总体判断用于检查评价器的合理性；它不等于独立盲测或完整的人类逐项打分数据。</p></section>'
    body+='<section><h2>005 示例：R2、D2 的错误现在如何进入评分？</h2><p>逐器件比较主体、引脚笔画及周围导线短段，局部容差 0.254 mm。R2、D2 的可见空隙不会因在整张图中占比小而被忽略。下图为实际参与局部评分的去文字图。</p>'
    examples={}
    for model in models:
        entry=next((r for r in summary['results'] if r['group']==model and r['sample']=='005' and r.get('score') is not None),None)
        if entry:examples[model]=json.loads(Path(entry['output'],'report.json').read_text(encoding='utf8'))
    if examples:
        for ref in ('R2','D2'):
            body+='<h3>'+ref+'</h3><div class="grid" style="grid-template-columns:repeat('+str(len(examples)+1)+',minmax(0,1fr))">'
            source=next(iter(examples.values()))['checks']['native']['local_shapes'][ref]
            body+=image_figure(source['artifacts']['reference'],'参考 · '+ref,crop=True)
            for model,report in examples.items():
                glyph=report['checks']['native']['local_shapes'][ref]
                body+=image_figure(glyph['artifacts']['candidate'],model+' · '+ref+f' · F1 {glyph["foreground_f1"]:.3%}',crop=True)
            body+='</div>'
        body+='<h3>005 各项得分</h3><table><tr><th>项目</th>'
        for model in examples:body+='<th>'+esc(model)+'</th>'
        body+='</tr>'
        for key,(label,weight) in SCORE_LABELS.items():
            body+='<tr><td>'+esc(label)+f' / {weight}</td>'
            for report in examples.values():body+=f'<td>{report["score_breakdown"][key]:.4f}</td>'
            body+='</tr>'
        body+='</table><p>保留每项的实际优劣：总分领先不要求所有子项都领先。电气连接与可见形状提供不同证据，不能互相替代。</p>'
    body+='</section><section><h2>公式与预处理修正</h2><p><code>f(q)=[exp(−5√(1−q))−exp(−5)]/[1−exp(−5)]</code>。q 为 100%、99%、95%、90% 时，保留的项目分数分别为 100%、60.39%、32.24%、20.04%。参数在本轮模型比较前固定。</p><p>可见器件/参数、端子位置、电气路径使用该非线性函数；其余三项保留 F1 连续计分。器件等权及 RMS 误差汇总防止小器件错误被大芯片或全图平均稀释。</p><p>CLI 必须为 KiCad 10.0.7；两个输入接受 10.0 系列，文件头仅写 10.0 即可。只导出原样副本，不迁移、不升级、不重存；版本不符或证明不足直接拒绝。</p></section>'
    (output/'comparison.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>共同样本验证 · v7</title><style>'+CSS+'</style><main>'+body+'</main>'+ZOOM+'</html>',encoding='utf8')
    (output/'common-comparison.json').write_text(json.dumps({'models':models,'selection':'common fully scored candidates; invalid inputs remain separately listed','rows':rows},ensure_ascii=False,indent=2),encoding='utf8')


def publish_batch(summary, output):
    output=Path(output)
    reports={}
    for row in summary['results']:
        folder=Path(row['output']); path=folder/'report.json'
        if not path.is_file(): continue
        report=json.loads(path.read_text(encoding='utf8'))
        report['batch_context']={'group':row['group'],'sample':row['sample'],'summary_href':Path(os.path.relpath(output/'summary.html',folder)).as_posix()}
        invariant={k:report.get(k) for k in ('status','passed','diagnostic_score','score_breakdown','policy','config')}
        write_report(report,folder)
        assert invariant=={k:report.get(k) for k in invariant}, 'Presentation changed evaluation metrics'
        row.update(status=report['status'],passed=report['passed'],score=report.get('diagnostic_score'),
                   score_breakdown=report.get('score_breakdown',{}),report=str(folder/'report.html'),
                   failed_checks=[k for k,c in report.get('checks',{}).items() if not c['passed']],
                   explanation=brief(report))
        reports[(row['group'],row['sample'])]=report
    summary.update(total=len(summary['results']),completed=len(summary['results']),passed=sum(r['passed'] for r in summary['results']),
                   failed=sum(r['status']=='fail' for r in summary['results']),errors=sum(r['status'] not in {'pass','fail'} for r in summary['results']))
    statistics,common=group_statistics(summary['results'])
    summary['group_statistics']=statistics
    summary['common_scored_samples']=common
    summary['presentation_revision']='2026-11-23-readable-evidence'
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
    body='<header><div class="eyebrow">KiCad 10.0.7 · 当前 v7 指标 · 全目录实测</div><h1>原理图还原结果检查总览</h1><p>从总分进入具体问题，用完整图片、局部截图和真实网络示例理解差异。</p></header>'
    scored=sum(r.get('score') is not None for r in summary['results'])
    body+='<div class="six">'
    for label,number in [('发现的候选',summary['total']),('已完成评分',scored),('必检项全通过',summary['passed']),('未通过必检',summary['failed']),('真值不可评价',sum(v['invalid_reference'] for v in statistics.values())),('候选无效',sum(v['invalid_candidate'] for v in statistics.values()))]:
        body+=f'<div class="metric"><span>{label}</span><strong>{number}</strong></div>'
    body+='</div><section><h2>评测范围与统计口径</h2><p>递归检查 <code>reconstructed_eval</code> 下所有 <code>.kicad_sch</code>，按完全相同文件名匹配参考真值。所有输入使用相同 v7 阈值，六项权重保持不变；三个原二值项使用同一陡降非线性公式，并加入逐器件局部形状检查。</p>'
    body+='<p class="callout warning">未评分不等于 0 分。真值歧义与候选无效单列；下方均分仅针对有有效分数的文件，不把缺失分数混入均值。不同目录的样本覆盖不同，不能仅按这个条件均分判断整体优劣。</p><div class="tablewrap"><table><tr><th>结果目录</th><th>总数</th><th>已评分</th><th>通过</th><th>未通过</th><th>真值问题</th><th>候选无效</th><th>已评分均分</th><th>共同已评分样本均分</th></tr>'
    for group,stats in sorted(statistics.items()):
        avg=f'{stats["scored_mean"]:.2f}' if stats['scored_mean'] is not None else '—'
        paired=f'{stats["common_scored_mean"]:.2f}（{stats["common_scored_count"]} 份）' if stats['common_scored_mean'] is not None else '—'
        body+=f'<tr><td>{esc(group)}</td><td>{stats["total"]}</td><td>{stats["scored"]}</td><td>{stats["passed"]}</td><td>{stats["failed"]}</td><td>{stats["invalid_reference"]}</td><td>{stats["invalid_candidate"]}</td><td>{avg}</td><td>{paired}</td></tr>'
    body+='</table></div><p class="muted">共同已评分样本：'+esc('、'.join(n.split('__',1)[0] for n in common))+ '。这项对照也只反映此子集；候选无效记录仍应结合覆盖统计阅读。</p></section>'
    body+='<section><h2>所有候选的分数与入口</h2><p>每行对应一个实际文件。点击样本号打开有图片、有解释的独立报告；“—”表示无法生成有效分数。</p><div class="toolbar"><select id="group"><option value="">全部目录</option>'
    for group in sorted(statistics): body+=f'<option>{esc(group)}</option>'
    body+='</select><select id="state"><option value="">全部状态</option><option value="pass">完全吻合</option><option value="fail">未通过必检</option><option value="invalid_reference">真值不可评价</option><option value="invalid_candidate">候选无效</option></select><input id="query" placeholder="搜索样本号或名称" aria-label="搜索样本"><span id="visible-count"></span></div><div class="tablewrap"><table id="results"><thead><tr><th>目录</th><th>样本</th><th>状态</th><th>总分</th>'
    for label,weight in SCORE_LABELS.values(): body+=f'<th>{esc(label)}<br><small>/{weight}</small></th>'
    body+='<th>主要结论</th></tr></thead><tbody>'
    for row in summary['results']:
        report=reports.get((row['group'],row['sample']),{})
        href=Path(row['report']).relative_to(output).as_posix() if row.get('report') else '#'
        score=f'{row["score"]:.2f}' if row.get('score') is not None else '—'
        cls='pass' if row['passed'] else 'fail'
        body+=f'<tr data-group="{esc(row["group"])}" data-state="{esc(row["status"])}" data-name="{esc(row["name"].lower())}"><td>{esc(row["group"])}</td><td><a href="{esc(href)}" title="{esc(row["name"])}"><b>{esc(row["sample"])}</b> · 查看报告</a></td><td><span class="badge {cls}">{esc(STATUS.get(row["status"],row["status"]))}</span></td><td class="number"><b>{score}</b></td>'
        for key in SCORE_LABELS:
            value=row.get('score_breakdown',{}).get(key)
            body+='<td class="number">'+(f'{value:.2f}' if value is not None else '—')+'</td>'
        body+='<td>'+esc(row.get('explanation',brief(report) if report else row.get('error','未完成')) )+'</td></tr>'
    body+='</tbody></table></div></section>'
    body+='<section><h2>同一样本的直接对照</h2><p class="muted">保留未完成评分与缺少提交的状态，避免只比较成功生成分数的结果。</p><table><tr><th>样本号</th>'
    groups=sorted(statistics)
    for group in groups: body+='<th>'+esc(group)+'</th>'
    body+='</tr>'
    for sample in sorted({r['sample'] for r in summary['results']}):
        body+='<tr><td>'+esc(sample)+'</td>'
        for group in groups:
            row=next((r for r in summary['results'] if r['sample']==sample and r['group']==group),None)
            if row:
                href=Path(row['report']).relative_to(output).as_posix() if row.get('report') else '#'
                value=f'{row["score"]:.2f}' if row.get('score') is not None else STATUS.get(row['status'],row['status'])
                body+=f'<td><a href="{esc(href)}">{esc(value)}</a></td>'
            else: body+='<td class="muted">此目录无提交</td>'
        body+='</tr>'
    body+='</table></section><section><h2>如何读报告：本次真实示例</h2>'
    example=next(((r,report) for r in summary['results'] if (report:=reports.get((r['group'],r['sample']))) and named_differences(report.get('checks',{}).get('topology',{}))[0]),None)
    if example:
        row,report=example
        changes,_=named_differences(report['checks']['topology'])
        net=min(changes,key=lambda v:(max(len(v['reference']),len(v['candidate'])),v['name']))
        href=Path(row['report']).relative_to(output).as_posix()
        body+=f'<h3>示例 1 · {esc(row["group"])} / {esc(row["sample"])}：同名网络也可能接错端子</h3>'+connection_diagram(net)+f'<p>两种检查 <code>net_partition</code> 和 <code>named_nets</code> 从不同角度指出连接变化，不分别重复扣分。正确的网络不会列进差异表。<a href="{esc(href)}#connections">查看此样本的实际成员差异</a>。</p>'
        local=report.get('presentation',{}).get('pictures',{}).get('local',[])
        if local:
            crop=local[0]
            body+='<div class="grid">'+image_figure(crop['reference'],'参考局部 · '+crop['ref'],crop=True)+image_figure(crop['candidate'],'候选局部 · '+crop['ref'],crop=True)+'</div>'
    passed=next((r for r in summary['results'] if r['passed'] and r.get('score',100)<100),None)
    if passed:
        report=reports[(passed['group'],passed['sample'])]
        href=Path(passed['report']).relative_to(output).as_posix()
        body+=f'<h3>示例 2 · {esc(passed["group"])} / {esc(passed["sample"])}：通过必检也可以低于 100 分</h3><p>该文件得 {passed["score"]:.4f} 分，全部必检项通过；说明文字获得 {report["score_breakdown"]["annotation_text"]:.4f}/5 分。连续文字分保留少量内容差异，所以“完全吻合”不意味着文字或像素逐点一致。<a href="{esc(href)}">查看图片及文字示例</a>。</p>'
    invalid=next((r for r in summary['results'] if r['status']=='invalid_reference'),None)
    if invalid:
        href=Path(invalid['report']).relative_to(output).as_posix()
        body+=f'<h3>示例 3 · {esc(invalid["sample"])}：真值自身有歧义</h3><p>参考 CAD 不能建立唯一器件身份；这不能归责于还原模型，也不计作零分。<a href="{esc(href)}">查看原始输入图片及重复记录示例</a>。</p>'
    body+='</section><section><h2>评分规则与证据范围</h2><div class="six">'
    for label,weight in SCORE_LABELS.values(): body+=f'<div class="metric"><span>{esc(label)}</span><strong>{weight} 分</strong></div>'
    body+='</div><p>器件、端子位置、电气路径使用连续非线性公式 f(q)=[exp(−5√(1−q))−exp(−5)]/[1−exp(−5)]；器件项包含局部形状检查。连接按连接对 F1 与端子清单 F1 的乘积计分；说明文字和全图渲染按各自 F1 连续计分。允许一次全局等比缩放和平移，电气几何容差 2.54 mm，纯电气图形 F1 ≥ 0.9 且最大墨迹距离 ≤ 2.54 mm。</p><p>隐藏名称、编号、字段存储方式、电气类型及多单元组织不计分；非电气对象位置不计分。报告提供含文字的完整渲染、局部器件裁切和去文字的计分图，三者用途不同。图片点击可放大，图片预览裁切不参与评分。</p><p>原始输入保持不变，每个文件均记录输入 SHA-256、版本、阈值、导出命令及原生网表。<a href="summary.json">下载汇总 JSON</a> · <a href="manifest.json">查看全部输入清单</a></p></section>'
    script='''<script>const rows=[...document.querySelectorAll('#results tbody tr')];function filter(){let g=document.getElementById('group').value,s=document.getElementById('state').value,q=document.getElementById('query').value.toLowerCase();let n=0;rows.forEach(r=>{let show=(!g||r.dataset.group===g)&&(!s||r.dataset.state===s)&&(!q||r.dataset.name.includes(q));r.hidden=!show;if(show)n++});document.getElementById('visible-count').textContent=n+' / '+rows.length+' 份'}['group','state','query'].forEach(id=>document.getElementById(id).addEventListener('input',filter));filter();</script>'''
    (output/'summary.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>全部原理图还原结果 · 检查报告</title><style>'+CSS+'</style><main>'+body+'</main>'+ZOOM+script+'</html>',encoding='utf8')
    (output/'index.html').write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=summary.html"><a href="summary.html">打开检查总览</a>',encoding='utf8')
    write_common_comparison(summary,output)
    return summary
