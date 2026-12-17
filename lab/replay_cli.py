"""Offline analysis entry point; does not import camera/GUI/login code."""
import argparse
import json
from pathlib import Path
from replay import (load_recording,compare,search,export_report,strict_json,validate_roles,
                    original_timing,canonical,digest)


def main(argv=None):
    parser=argparse.ArgumentParser(description='SRTP 独立评估离线回放与模型/参数对照')
    parser.add_argument('records',nargs='+',help='评估JSON或旧评估CSV')
    parser.add_argument('--config',help='方案配置JSON：plans或grid，以及用途roles和隔离policy')
    parser.add_argument('--output',required=True,help='新的报告目录，不覆盖已有结果')
    parser.add_argument('--frames',action='store_true',help='同时导出逐帧CSV，最多50万帧计算')
    args=parser.parse_args(argv)
    records=[load_recording(p) for p in args.records]
    config=strict_json(Path(args.config).read_text(encoding='utf-8-sig')) if args.config else {}
    roles=config.get('roles',{})
    warnings=validate_roles(records,roles,config.get('policy','session'))
    if 'grid' in config:
        if args.frames:raise ValueError('搜索先导出汇总，再以选定参数配置运行 --frames 逐帧对照')
        if warnings:raise ValueError('参数搜索无法证明隔离：'+'；'.join(warnings))
        result=search(records,config.get('base',original_timing(records[0])),config['grid'],roles=roles)
    else:
        plans=config.get('plans',[{'name':'原始参数'}])
        for plan in plans:
            if 'model_file' in plan:
                path=(Path(args.config).resolve().parent/plan.pop('model_file')).resolve()
                if path.stat().st_size>8*1024*1024:raise ValueError('模型文件过大')
                plan['model']=strict_json(path.read_text(encoding='utf-8-sig'))
        result=compare(records,plans,keep_trace=args.frames)
    result['roles']=roles;result['policy']=config.get('policy','session');result['notes']+=warnings
    if args.config:result['config_sha256']=digest(args.config)
    export_report(result,args.output)
    print(json.dumps(dict(output=str(Path(args.output).resolve()),plans=len(result['plans']),
                         certified=all(v['passed'] for v in result['verification'])),ensure_ascii=False))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,KeyError,TypeError,EOFError) as error:
        raise SystemExit('离线分析失败：'+str(error))
