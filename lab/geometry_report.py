"""Offline comparison of M4.4+ aggregates. Never read raw captures or fit parameters."""
import argparse
from html import escape
import json
import math
from pathlib import Path
from statistics import median

from geometry_profile import digest

MODELS = {'three':'三参数','eight':'八参数'}


def number(v):
    return type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 1e6


def check_result(item):
    if 'error' in item and isinstance(item['error'],str) and len(item)==1:
        return
    errors = item['median_px']
    n = item['paired']
    if (type(n) is not int or not 0 <= n <= 8 or type(item['preferred']) is not bool
            or not isinstance(item['reason'],str) or not isinstance(errors,list)
            or len(errors) not in (0,2) or not all(map(number,errors))
            or (errors and n < 7) or (item['preferred'] and not errors)):
        raise ValueError


def read(path):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError('汇总文件超过 64 KiB')
    try:
        r = json.loads(path.read_text(encoding='utf8'))
        if (r['schema'] != 'srtp.geometry.research.v1' or r['source'] not in ('calibrated','assumed')
                or r['train_count'] != 16 or r['validation_count'] != 8
                or len(r['size']) != 2 or not all(type(i) is int and 0 < i <= 16384 for i in r['size'])
                or not all(number(r[k]) and r[k] > 0 for k in ('fx','fy'))
                or type(r['passed_three']) is not bool or not isinstance(r.get('configuration',''),str)
                or not isinstance(r.get('recheck',{}),dict)
                or not r.get('recheck',{}).keys() <= MODELS.keys()):
            raise ValueError
        for value in [r['blind_three']['focal'],r.get('blind_eight_px')]:
            if value is not None and not (number(value) and value>0):
                raise ValueError
        reasons = r['blind_three'].get('reasons',[])
        if (not isinstance(reasons,list) or not all(isinstance(s,str) for s in reasons)
                or not isinstance(r.get('blind_eight_error',''),str)):
            raise ValueError
        for key in MODELS:
            check_result(r[key])
        for item in r.get('recheck',{}).values():
            check_result(item)
        digest(r)
        return r
    except (TypeError,ValueError,OverflowError,KeyError,RecursionError):
        raise ValueError(f'{path.name} 不是有效的个人几何汇总，请勿选择内参或个人参数文件') from None


def comparison(paths):
    runs = [read(p) for p in paths]
    if not runs:
        raise ValueError('请至少选择一份汇总')
    if len({digest(r) for r in runs}) != len(runs):
        raise ValueError('发现内容完全相同的汇总，请去除副本')
    if len({(r['source'],tuple(r['size']),r['fx'],r['fy'],r.get('configuration')) for r in runs}) != 1:
        raise ValueError('请分开对比不同内参、分辨率、模型和旧格式的汇总')
    # Only full coverage guarantees that both medians used the same 8 views.
    common = [r for r in runs if all(r[k].get('paired')==8 and r[k]['median_px'] for k in MODELS)]
    ref = (runs[0]['fx']+runs[0]['fy'])/2 if runs[0]['source']=='calibrated' else None
    results = {}
    for key in MODELS:
        values = [r['blind_three']['focal'] if key=='three' else r.get('blind_eight_px') for r in runs]
        errors = [abs(f/ref-1)*100 for f in values if f and ref]
        gains = [r[key]['median_px'][0]-r[key]['median_px'][1] for r in common]
        results[key] = dict(focal=values, deviation=median(errors) if errors else None,
                            gain=median(gains) if gains else None,
                            passed=sum(r[key].get('preferred',False) for r in runs),
                            scored=sum(bool(r[key].get('median_px')) for r in runs))
    return runs,results,len(common),ref


def fmt(value,unit):
    return '—' if value is None else f'{value:.3f} {unit}'


def render(paths):
    runs,results,n,ref = comparison(paths)
    total = len(runs)
    source = '标定焦距均值 '+fmt(ref,'px') if ref else '假设焦距，不计算盲估偏差'
    size = ' × '.join(map(str,runs[0]['size']))
    note = '' if runs[0].get('configuration') else ' · 无配置指纹，请自行核对设备与设置'
    output = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>个人几何实验对比</title>
<style>
body{margin:32px auto;padding:0 20px;max-width:1000px;background:#0c1625;color:#e4eefc;
font:15px/1.65 "Microsoft YaHei UI",sans-serif}h1{margin-bottom:0}h2{font-size:18px;margin:30px 0 6px}
p,small{color:#a7bfd7}b{color:#51ddcd}section{overflow:auto}table{width:100%;border-collapse:collapse;
background:#122339}th,td{padding:10px;text-align:left;border-bottom:1px solid #294059;white-space:nowrap}
th{color:#b0c7e2}i{display:block;height:5px;margin:3px 0;background:#ffc16c}i+i{background:#51ddcd}
@media print{body,table{background:white;color:black}p,b,th,small{color:#234}}
</style><body><h1>个人几何实验对比</h1>''',
              f'<p>{total} 份汇总 · {size} · {source}{note}</p>',
              '<h2>两种脸型模型</h2><section><table><tr><th>模型</th><th>可评分</th><th>像素筛选通过</th>'
              '<th>配对改善中位数</th><th>盲估成功</th><th>盲估绝对相对偏差中位数</th></tr>']
    for key,name in MODELS.items():
        s = results[key]
        output.append(f"""<tr><td>{name}</td><td>{s['scored']}/{total}</td><td>{s['passed']}/{total}</td>
<td>{fmt(s['gain'],'px')}</td><td>{sum(v is not None for v in s['focal'])}/{total}</td>
<td>{fmt(s['deviation'],'%')}</td></tr>""")
    output.append(f'''</table></section><p>改善 = 标准误差 − 候选误差。仅统计两种模型均配齐 8 个验证视角的 {n} 轮。
偏差以标定 fx、fy 均值为参照，包括筛选未通过的成功求解。每份汇总权重相等。</p>
<h2>逐轮重投影误差</h2><p>金色为标准模板，<b>青色为候选</b>。同一比例，越短误差越小。盲估焦距按三参数 / 八参数排列。</p>
<section><table><tr><th>序号</th><th>三参数 · px</th><th>八参数 · px</th><th>盲估 · px</th><th>三参数焦距筛选</th></tr>''')
    peak = max([.001]+[v for r in runs for key in MODELS for v in r[key].get('median_px',[])])
    details = []
    for i,r in enumerate(runs):
        output.append(f'<tr><td>{i+1:02d}</td>')
        for key,name in MODELS.items():
            item = r[key]
            values = item.get('median_px')
            label = '通过' if item.get('preferred') else '未通过'
            text = f'{values[0]:.3f} → {values[1]:.3f} · {label}' if values else '无法评分'
            bars = ''.join(f'<i style="width:{v/peak*100:.3f}%"></i>' for v in values or [])
            output.append(f'<td>{text}{bars}</td>')
            if not item.get('preferred'):
                details.append(f"{i+1:02d} · {name} · "+escape(item.get('error',item.get('reason',''))))
            if key in r.get('recheck',{}):
                prior = r['recheck'][key]
                score = ' → '.join(f'{v:.3f}' for v in prior.get('median_px',[]))
                details.append(f"{i+1:02d} · 旧{name}复验 · "+(score+' px · ' if score else '')+
                               escape(prior.get('reason',prior.get('error',''))))
        focus = ' / '.join(fmt(results[key]['focal'][i],'') for key in MODELS)
        if not r['passed_three']:
            reasons = '、'.join(r['blind_three'].get('reasons',[]))
            details.append(f'{i+1:02d} · 三参数焦距筛选 · '+escape(reasons or '未通过'))
        if not r.get('blind_eight_px'):
            details.append(f'{i+1:02d} · 八参数盲估 · '+escape(r.get('blind_eight_error','未求得')))
        output.append(f'<td>{focus}</td><td>'+('通过' if r['passed_three'] else '未通过')+'</td></tr>')
    output.append('</table></section>')
    if details:
        output.append('<h2>未通过原因与旧参数复验</h2><p>'+'<br>'.join(details)+'</p>')
    output.append('<p>仅统计已保存汇总，未完成采集需另记。请按同人、同眼镜、同设备配置分组。'
                  '同轮留出结果不能证明物理距离、注视方向或翻页准确率。</p></body></html>')
    return ''.join(output)


def save_report(paths,out):
    html = render(paths)
    with Path(out).with_suffix('.html').open('x',encoding='utf8') as fp:
        fp.write(html)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs',nargs='+')
    parser.add_argument('--out',required=True)
    args = parser.parse_args()
    try:
        save_report(args.inputs,args.out)
    except (OSError,ValueError) as exc:
        parser.error(str(exc))
