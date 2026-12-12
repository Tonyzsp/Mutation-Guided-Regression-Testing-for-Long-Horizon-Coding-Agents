from __future__ import annotations
import argparse, ast, csv, hashlib, json, shutil
from collections import Counter
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
ROOT=Path(__file__).resolve().parents[2]
BASE=ROOT/'artifacts/results/rq1_equal_test_count_50_20261127'
MG=BASE/'mg_50'
SOURCE=MG/'frozen_suite'
DEST=ROOT/'artifacts/mg50_final'
PACKAGE_ROOT=ROOT/'data/checkpoints/checkpoint_packages_rq1_full_36x1'
STAGES=[('wave4',ROOT/'artifacts/results/mg50w4v','04','artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_calls_v5'),('wave5',ROOT/'artifacts/results/mg50w5v','05','artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_calls_v6'),('wave6',ROOT/'artifacts/results/mg50w6v','06','artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_calls_v7')]
import sys
sys.path.insert(0,str(ROOT/'scripts'))
from validate_and_freeze_tests import filesystem_path
def read(p):
 with open(filesystem_path(p),'r',encoding='utf-8') as f: return json.load(f)
def sha_bytes(b): return hashlib.sha256(b).hexdigest()
def sha_file(p):
 with open(filesystem_path(p),'rb') as f: return sha_bytes(f.read())
def hash_components(task_dir):
 rows=[]
 for top in ('base_tests','generated_tests'):
  parent=task_dir/top
  for p in sorted(parent.rglob('*')):
   if p.is_file(): rows.append({'path':f'{top}/{p.relative_to(parent).as_posix()}','sha256':sha_file(p)})
 rows.sort(key=lambda r:r['path'])
 return sha_bytes(json.dumps(rows,sort_keys=True,separators=(',',':')).encode('utf-8'))
def test_count(path):
 tree=ast.parse(path.read_text(encoding='utf-8'),filename=str(path))
 fns=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith('test_')]
 if len(fns)!=1: raise ValueError(f'{path} expected exactly one top-level test function, got {len(fns)}')
 return 1
def accepted_for_task(task):
 accepted=[]
 for wave,root,slot,genroot_rel in STAGES:
  d=root/task/slot
  vp=d/'validation.jsonl'; rp=(ROOT/genroot_rel)/task/slot/'candidate_response.json'
  if not vp.is_file() or not rp.is_file(): continue
  candidates={x['relative_path']:x for x in read(rp).get('tests',[])}
  for line in vp.read_text(encoding='utf-8').splitlines():
   if not line.strip(): continue
   row=json.loads(line)
   if row.get('status')!='retained': continue
   if row.get('correctness_review',{}).get('verdict')!='correct': raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: incorrect/uncertain review retained')
   if row.get('static_check')!='passed': raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: static check not passed')
   runs=row.get('runs',[])
   if len(runs)!=3 or not all(x.get('passed') is True for x in runs): raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: missing 3 C1 passes')
   targets=row.get('target_mutant_results',[])
   if not targets or not all(x.get('killed') is True and x.get('repeat_runs')==3 and len(x.get('repetition_results',[]))==3 and all(y.get('killed') is True for y in x['repetition_results']) for x in targets): raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: missing triple target kills')
   candidate=candidates.get(row.get('candidate_path'))
   if not candidate or not isinstance(candidate.get('content'),str): raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: missing response test content')
   content=candidate['content']; digest=sha_bytes(content.encode('utf-8'))
   if row.get('content_sha256')!=digest: raise ValueError(f'{task}/{wave}/{row.get("candidate_path")}: content hash mismatch')
   accepted.append({'wave':wave,'filename':PurePosixPath(row['candidate_path']).name,'candidate_path':row['candidate_path'],'content':content,'content_sha256':digest,'correctness_review':row['correctness_review'],'target_mutant_results':targets,'c1_runs':runs,'generation_dir':str((ROOT/genroot_rel)/task/slot),'validation_dir':str(d),'target_mutant_ids':[x['mutant_id'] for x in targets]})
 return accepted
def collect():
 tasks=sorted(p.name for p in PACKAGE_ROOT.iterdir() if p.is_dir())
 if len(tasks)!=36: raise ValueError(f'expected 36 packages, found {len(tasks)}')
 seed_counts={}; additions={}; target_ids=set(); task_info={}
 for task in tasks:
  src=SOURCE/task/'C1'; man=read(src/'suite_manifest.json'); existing=sorted((src/'generated_tests').glob('*.py'))
  if man.get('selected_generated_test_count')!=len(existing): raise ValueError(f'{task}: MG39 file count mismatch')
  if len(existing)!=sum(test_count(p) for p in existing): raise ValueError(f'{task}: MG39 is not one function/file')
  if man.get('source_checkpoint')!='C1' or man.get('task_id')!=task: raise ValueError(f'{task}: malformed MG39 manifest')
  seed_counts[task]=len(existing)
  extra=accepted_for_task(task); additions[task]=extra
  oldnames={p.name for p in existing}; names=set(oldnames)
  for item in extra:
   if item['filename'] in names: raise ValueError(f'{task}: test filename collision {item["filename"]}')
   names.add(item['filename']); test_count_from_content(item['filename'],item['content'])
   target_ids.update(item['target_mutant_ids'])
  package=read(PACKAGE_ROOT/task/'C1/package.json')
  if man.get('source_base_tests_sha256')!=package.get('base_tests_sha256'): raise ValueError(f'{task}: MG39 base-test hash differs from checkpoint package')
  task_info[task]={'package':package,'old_manifest':man,'old_files':existing}
 total_old=sum(seed_counts.values()); total_new=sum(len(x) for x in additions.values())
 if total_old!=39: raise ValueError(f'expected MG39 starting count 39, got {total_old}')
 if total_new!=11: raise ValueError(f'expected exactly 11 new retained tests across waves 4-6, got {total_new}')
 if total_old+total_new!=50: raise ValueError('expected exactly 50 total MG additions')
 return tasks,seed_counts,additions,target_ids,task_info
def test_count_from_content(name,content):
 tree=ast.parse(content,filename=name)
 fns=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith('test_')]
 if len(fns)!=1: raise ValueError(f'{name}: expected one top-level test function, got {len(fns)}')

def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--preflight-only',action='store_true'); a=ap.parse_args()
 tasks,seeds,adds,target_ids,info=collect()
 summary={'tasks':len(tasks),'mg39_tests':sum(seeds.values()),'wave4_retained':sum(1 for t in tasks for x in adds[t] if x['wave']=='wave4'),'wave5_retained':sum(1 for t in tasks for x in adds[t] if x['wave']=='wave5'),'wave6_retained':sum(1 for t in tasks for x in adds[t] if x['wave']=='wave6'),'new_tests':sum(len(x) for x in adds.values()),'final_total':sum(seeds.values())+sum(len(x) for x in adds.values()),'tasks_with_new_tests':sum(bool(x) for x in adds.values()),'unique_target_mutants':len(target_ids),'by_task':{t:{'prior':seeds[t],'new':len(adds[t]),'new_tests':[x['filename'] for x in adds[t]]} for t in tasks if adds[t]}}
 if a.preflight_only:
  print(json.dumps(summary,ensure_ascii=False,indent=2)); return
 if DEST.exists(): raise FileExistsError(f'refuse overwrite {DEST}')
 rows=[]; all_hashes={}; target_ids=set(); total=0
 for task in tasks:
  src=SOURCE/task/'C1'; package=info[task]['package']; out=DEST/task/'C1'; out.mkdir(parents=True)
  shutil.copytree(filesystem_path(src/'base_tests'),filesystem_path(out/'base_tests'))
  shutil.copytree(filesystem_path(src/'generated_tests'),filesystem_path(out/'generated_tests'))
  old=info[task]['old_manifest']; selected=list(old.get('selected_tests',[]))
  if len(selected)!=seeds[task]: raise ValueError(f'{task}: MG39 selected_tests manifest mismatch')
  for item in selected: target_ids.update(item.get('target_mutant_ids',[]))
  for item in adds[task]:
   output=out/'generated_tests'/item['filename']
   output.write_text(item['content'],encoding='utf-8',newline='\n'); test_count(output)
   stage_root=next(r for w,r,slot,_ in STAGES if w==item['wave'])
   slot=next(slot for w,r,slot,_ in STAGES if w==item['wave'])
   selected.append({'path':f'generated_tests/{item["filename"]}','sha256':sha_file(output),'source_stage':f'C1-only MG supplemental {item["wave"]}','source_validation':(stage_root/task/slot/'validation.jsonl').relative_to(ROOT).as_posix(),'source_candidate_path':item['candidate_path'],'candidate_content_sha256':item['content_sha256'],'correctness_review':item['correctness_review'],'target_mutant_ids':item['target_mutant_ids'],'target_mutant_results':item['target_mutant_results'],'c1_candidate_runs':item['c1_runs'],'target_audit_status':'triple_killed','target_audit_repeat_count':3})
   target_ids.update(item['target_mutant_ids'])
   rows.append({'task_id':task,'wave':item['wave'],'test_file':item['filename'],'candidate_path':item['candidate_path'],'sha256':item['content_sha256'],'target_mutant_ids':';'.join(item['target_mutant_ids']),'target_mutant_count':len(item['target_mutant_ids']),'correctness_review':'correct','source_validation':(stage_root/task/slot/'validation.jsonl').relative_to(ROOT).as_posix()})
  suite_sha=hash_components(out); all_hashes[task]=suite_sha; total+=len(selected)
  man={'format':'rq1-equal-test-count-suite/v1','method':'mg_50','task_id':task,'source_checkpoint':'C1','status':'awaiting_final_composite_c1_validation','validation_status':'pending','source_workspace_revision':package['workspace_revision'],'source_base_tests_sha256':package['base_tests_sha256'],'selected_generated_test_count':len(selected),'selected_tests':selected,'suite_sha256':suite_sha}
  (out/'suite_manifest.json').write_text(json.dumps(man,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
  if len(selected)!=seeds[task]+len(adds[task]): raise ValueError(f'{task}: output selected count mismatch')
 if total!=50 or sum(seeds.values())!=39 or sum(len(x) for x in adds.values())!=11: raise ValueError('final suite counts do not equal MG39 + 11 = 50')
 cohort={'format':'rq1-equal-test-count-cohort/v1','status':'awaiting_final_composite_c1_validation','method':'MG-50','target_added_tests':50,'starting_mg39_tests':39,'supplemental_tests':11,'wave4_tests':summary['wave4_retained'],'wave5_tests':summary['wave5_retained'],'wave6_tests':summary['wave6_retained'],'actual_added_tests':total,'task_count':36,'tasks_with_additions':sum(bool(seeds[t]+len(adds[t])) for t in tasks),'tasks_with_supplemental_additions':summary['tasks_with_new_tests'],'distinct_target_mutants':len(target_ids),'target_mutant_ids_sha256':sha_bytes('\n'.join(sorted(target_ids)).encode('utf-8')),'future_checkpoint_information_used':False,'regression_outcomes_used':False,'source_mg39_root':SOURCE.relative_to(ROOT).as_posix(),'suite_sha256_by_task':all_hashes,'records':[{'task_id':t,'starting_tests':seeds[t],'supplemental_tests':len(adds[t]),'total_tests':seeds[t]+len(adds[t]),'suite_sha256':all_hashes[t]} for t in tasks]}
 (DEST/'cohort_manifest.json').write_text(json.dumps(cohort,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
 with (DEST/'mg50_supplemental_test_audit.csv').open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=['task_id','wave','test_file','candidate_path','sha256','target_mutant_ids','target_mutant_count','correctness_review','source_validation']); w.writeheader(); w.writerows(rows)
 print(json.dumps({'built':str(DEST.relative_to(ROOT).as_posix()),'added_tests':total,'new_tests':11,'by_wave':{'wave4':summary['wave4_retained'],'wave5':summary['wave5_retained'],'wave6':summary['wave6_retained']},'tasks_with_supplemental_additions':summary['tasks_with_new_tests'],'distinct_target_mutants':len(target_ids)},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
