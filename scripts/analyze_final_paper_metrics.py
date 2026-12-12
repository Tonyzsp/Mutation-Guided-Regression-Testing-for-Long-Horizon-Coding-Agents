import csv, hashlib, json, math, random, statistics, sys
from collections import defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
R=ROOT/"artifacts/results/rq1_equal_test_count_50_20261127"
F=R/"final_three_suite_metrics_20261128"
OUT=R/"final_paper_analysis_20261128"
MGROOT=ROOT/"artifacts/mg50_final"
sys.path.insert(0,str(ROOT/"scripts"))
import run_mutant_family_triage as classifier

def read_csv(p):
    with p.open(encoding="utf-8-sig",newline="") as f: return list(csv.DictReader(f))
def read_json(p): return json.loads(p.read_text(encoding="utf-8-sig"))
def sha(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1048576),b""): h.update(b)
    return h.hexdigest()
def write_csv(p,rows):
    with p.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),extrasaction="ignore"); w.writeheader(); w.writerows(rows)
def rank(v):
    ix=sorted(range(len(v)),key=v.__getitem__); out=[0.0]*len(v); i=0
    while i<len(ix):
        j=i+1
        while j<len(ix) and v[ix[j]]==v[ix[i]]: j+=1
        for k in range(i,j): out[ix[k]]=(i+1+j)/2
        i=j
    return out
def corr(x,y):
    mx,my=statistics.fmean(x),statistics.fmean(y); a=[z-mx for z in x]; b=[z-my for z in y]
    den=math.sqrt(sum(z*z for z in a)*sum(z*z for z in b))
    return sum(u*v for u,v in zip(a,b))/den if den else None
def spearman(x,y): return corr(rank(x),rank(y))
def qtile(v,p):
    z=(len(v)-1)*p; lo,hi=math.floor(z),math.ceil(z)
    return v[lo] if lo==hi else v[lo]+(v[hi]-v[lo])*(z-lo)
def exact_perm(d):
    dist={0:1}
    for x in d:
        nxt=defaultdict(int)
        for s,n in dist.items(): nxt[s+x]+=n; nxt[s-x]+=n
        dist=dict(nxt)
    obs=abs(sum(d))
    return sum(n for s,n in dist.items() if abs(s)>=obs)/(2**len(d))
def holm(ps):
    out={}; running=0
    for i,(k,p) in enumerate(sorted(ps.items(),key=lambda z:z[1])):
        running=max(running,min(1,(len(ps)-i)*p)); out[k]=running
    return out
def beta_cf(a,b,x):
    qab,qap,qam=a+b,a+1,a-1; c=1.; d=1-qab*x/qap
    if abs(d)<1e-300:d=1e-300
    d=1/d; h=d
    for m in range(1,301):
        m2=2*m; aa=m*(b-m)*x/((qam+m2)*(a+m2)); d=1+aa*d
        if abs(d)<1e-300:d=1e-300
        c=1+aa/c
        if abs(c)<1e-300:c=1e-300
        d=1/d; h*=d*c
        aa=-(a+m)*(qab+m)*x/((a+m2)*(qap+m2)); d=1+aa*d
        if abs(d)<1e-300:d=1e-300
        c=1+aa/c
        if abs(c)<1e-300:c=1e-300
        d=1/d; delta=d*c; h*=delta
        if abs(delta-1)<3e-14: break
    return h
def ibeta(x,a,b):
    if x<=0:return 0.
    if x>=1:return 1.
    bt=math.exp(math.lgamma(a+b)-math.lgamma(a)-math.lgamma(b)+a*math.log(x)+b*math.log1p(-x))
    return bt*beta_cf(a,b,x)/a if x<(a+1)/(a+b+2) else 1-bt*beta_cf(b,a,1-x)/b
def f_survival(f,df1,df2): return ibeta(df2/(df2+df1*f),df2/2,df1/2) if f>0 else 1.
def fit_ols(y,preds):
    n=len(y); cols=[[1.]*n]+preds; p=len(cols)
    a=[[sum(cols[i][r]*cols[j][r] for r in range(n)) for j in range(p)] for i in range(p)]
    b=[sum(cols[i][r]*y[r] for r in range(n)) for i in range(p)]
    m=[a[i][:]+[b[i]] for i in range(p)]
    for c in range(p):
        q=max(range(c,p),key=lambda r:abs(m[r][c]))
        if abs(m[q][c])<1e-12: raise ValueError("singular OLS design")
        m[c],m[q]=m[q],m[c]; z=m[c][c]; m[c]=[v/z for v in m[c]]
        for r in range(p):
            if r!=c:
                z=m[r][c]; m[r]=[u-z*v for u,v in zip(m[r],m[c])]
    beta=[m[i][-1] for i in range(p)]
    yp=[sum(beta[j]*cols[j][r] for j in range(p)) for r in range(n)]
    tss=sum((z-statistics.fmean(y))**2 for z in y); rss=sum((u-v)**2 for u,v in zip(y,yp))
    return {"r2":1-rss/tss if tss else 1.,"beta":beta,"p":p}
def edit_family(diff):
    old,new=classifier.extract_changed_lines(diff); ot=classifier.parse_changed_ast(old); nt=classifier.parse_changed_ast(new)
    k=classifier.inferred_edit_kind(ot,nt,old,new)
    if k.startswith("inferred_ast_literal"): return "inferred_ast_literal"
    if k.startswith("inferred_ast_operator"): return "inferred_ast_operator"
    if k.startswith(("inferred_ast_node","inferred_ast_name_or_shape")): return "inferred_ast_name_or_shape_edit"
    if k.startswith("inferred_unparsed"): return "inferred_unparsed_ast_edit"
    return "inferred_other_or_unresolved"

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    taskrows=read_csv(F/"manual_review_task_paired_results_20261128.csv")
    events=read_csv(F/"manual_review_reconciled_event_clusters_20261128.csv")
    cases={x["case_id"]:x for x in read_csv(F/"adjudicated_cases.csv")}
    mgms={x["task_id"]:x for x in read_csv(R/"mutation_score_final_three/mg_50_source_verified_v2/task_results.csv")}
    domains=read_json(ROOT/"config/rq3_task_domain_taxonomy_v1.json")["domains"]
    domain={t:d for d,ts in domains.items() for t in ts}
    evalman=read_json(R/"final_three_suite_evaluation_manifest_v2.json")
    assert len(taskrows)==36 and len(events)==152 and len(domain)==36
    D={}
    for r in taskrows:
        t=r["task_id"]; mg=int(r["mg_50_detected_episodes"]); van=int(r["vanilla_50_detected_episodes"]); ori=int(r["original_detected_episodes"])
        D[t]={**r,"domain":domain[t],"pairs":int(r["checkpoint_pairs"]),"union":int(r["confirmed_union_episodes"]),
          "mg":mg,"vanilla":van,"original":ori,"d_mgo":mg-ori,"d_mgv":mg-van,
          "mg_only":sum(e["task_id"]==t and e["mg_50_detected"]=="True" and e["vanilla_50_detected"]!="True" for e in events),
          "van_only":sum(e["task_id"]==t and e["vanilla_50_detected"]=="True" and e["mg_50_detected"]!="True" for e in events),
          "score":float(mgms[t]["mg_mutation_score_pct"]),"line":float(r["mg_50_line_coverage_percent"]),
          "branch":float(r["mg_50_branch_coverage_percent"]),"mg_tests":int(r["mg_50_added_tests"]),
          "van_tests":int(r["vanilla_50_added_tests"])}
    assert [sum(d[k] for d in D.values()) for k in ("original","vanilla","mg","union")]==[112,130,134,152]
    assert sum(d["mg_only"] for d in D.values())==22 and sum(d["van_only"] for d in D.values())==18

    # RQ1 paired task-cluster bootstrap and exact paired sign-flip permutations.
    diffs={"MG-50 - Original":[d["d_mgo"] for d in D.values()],
      "MG-50 - Vanilla-50":[d["d_mgv"] for d in D.values()]}
    rng=random.Random(20261128); RQ1={}; pvals={}
    for name,d in diffs.items():
        boot=sorted(statistics.fmean(d[rng.randrange(36)] for _ in range(36)) for _ in range(10000))
        p=exact_perm(d); pvals[name]=p; mean=statistics.fmean(d); sd=statistics.stdev(d)
        RQ1[name]={"n_tasks":36,"total_difference":sum(d),"mean_per_task":mean,
          "bootstrap_95ci_mean":[qtile(boot,.025),qtile(boot,.975)],
          "bootstrap_95ci_total_scaled36":[36*qtile(boot,.025),36*qtile(boot,.975)],
          "exact_permutation_p":p,"cohens_dz":mean/sd if sd else None,
          "tasks_MG_better_tied_worse":[sum(x>0 for x in d),sum(x==0 for x in d),sum(x<0 for x in d)]}
    adj=holm(pvals)
    for k in RQ1: RQ1[k]["holm_adjusted_p"]=adj[k]
    rq1={"paired_unit":"36 task clusters","bootstrap":{"replicates":10000,"seed":20261128,"interval":"95% percentile, linear interpolation"},
      "permutation":"exact two-sided paired sign flip over 2^36 task swaps; statistic is summed task difference","holm_family_size":2,
      "design_note":"Original, Vanilla-50, and MG-50 are compared at equal added-test count; generation budgets are not equal.",
      "comparisons":RQ1,"event_totals":{"Original":112,"Vanilla-50":130,"MG-50":134,"union":152},
      "unique_event_partition":{"shared_all_methods":112,"MG_only_vs_Vanilla":22,"Vanilla_only_vs_MG":18}}
    write_csv(OUT/"rq1_task_paired_differences.csv",[{"task_id":t,"domain":d["domain"],"checkpoint_pairs":d["pairs"],"union_episodes":d["union"],
      "original_episodes":d["original"],"vanilla50_episodes":d["vanilla"],"mg50_episodes":d["mg"],
      "mg_minus_original":d["d_mgo"],"mg_minus_vanilla":d["d_mgv"],"mg_only_vs_vanilla":d["mg_only"],"vanilla_only_vs_mg":d["van_only"]} for t,d in D.items()])
    (OUT/"rq1_statistics.json").write_text(json.dumps(rq1,indent=2)+"\n",encoding="utf-8")

    # RQ2 task correlations and coverage-controlled nested OLS.
    feats={"MG mutation score (%)":[d["score"] for d in D.values()],
      "MG statement coverage (%)":[d["line"] for d in D.values()],
      "MG branch coverage (%)":[d["branch"] for d in D.values()]}
    y=[float(d["mg_only"]) for d in D.values()]; ytotal=[float(d["mg"]) for d in D.values()]
    correlations=[{"outcome":out,"predictor":name,"n_tasks":36,"spearman_rho":spearman(x,yy)}
      for out,yy in [("MG-only episodes vs Vanilla-50",y),("MG total confirmed episodes",ytotal)] for name,x in feats.items()]
    exposure=[float(d["pairs"]) for d in D.values()]
    reduced=fit_ols(y,[feats["MG statement coverage (%)"],feats["MG branch coverage (%)"],exposure])
    full=fit_ols(y,[feats["MG statement coverage (%)"],feats["MG branch coverage (%)"],exposure,feats["MG mutation score (%)"]])
    df2=36-full["p"]; Fstat=max(0,(full["r2"]-reduced["r2"])/((1-full["r2"])/df2))
    means={k:statistics.fmean(v) for k,v in feats.items()}; sds={k:statistics.stdev(v) for k,v in feats.items()}
    diverg=[]
    for t,d in D.items():
        z=(d["score"]-means["MG mutation score (%)"])/sds["MG mutation score (%)"]
        zc=((d["line"]-means["MG statement coverage (%)"])/sds["MG statement coverage (%)"]+
            (d["branch"]-means["MG branch coverage (%)"])/sds["MG branch coverage (%)"])/2
        diverg.append((abs(z-zc),t,z-zc,d))
    rq2={"n_tasks":36,"primary_outcome":"MG-only unique confirmed episodes vs Vanilla-50","secondary_outcome":"MG total confirmed episodes",
      "spearman_correlations":correlations,
      "coverage_controlled_OLS":{"method":"exploratory OLS, task as unit","controls":["MG statement coverage","MG branch coverage","checkpoint pair count"],
        "reduced_model_R2":reduced["r2"],"full_model_R2":full["r2"],"delta_R2_after_adding_MG_mutation_score":full["r2"]-reduced["r2"],
        "nested_F_test":{"F":Fstat,"df1":1,"df2":df2,"p":f_survival(Fstat,1,df2)},
        "full_model_coefficients":{"intercept":full["beta"][0],"line_coverage":full["beta"][1],"branch_coverage":full["beta"][2],
          "checkpoint_pairs":full["beta"][3],"mutation_score":full["beta"][4]},
        "limit":"Exploratory association only; sparse counts and task heterogeneity prevent causal interpretation."},
      "representative_tasks":[{"task_id":t,"domain":d["domain"],"mutation_score_pct":d["score"],"line_coverage_pct":d["line"],
        "branch_coverage_pct":d["branch"],"mg_detected_episodes":d["mg"],"mg_only_vs_vanilla":d["mg_only"],"standardized_score_coverage_gap":gap}
        for gap,t,_,d in sorted(diverg,reverse=True)[:2]]}
    (OUT/"rq2_statistics.json").write_text(json.dumps(rq2,indent=2)+"\n",encoding="utf-8")
    write_csv(OUT/"rq2_task_metrics.csv",[{"task_id":t,"domain":d["domain"],"checkpoint_pairs":d["pairs"],"union_episodes":d["union"],
      "mg_detected_episodes":d["mg"],"mg_only_vs_vanilla":d["mg_only"],"mg_mutation_score_pct":d["score"],
      "mg_line_coverage_pct":d["line"],"mg_branch_coverage_pct":d["branch"]} for t,d in D.items()])
    write_csv(OUT/"rq2_correlations.csv",correlations)

    # RQ3 final suite verification and lineage.
    all_inventories={}; mutfam={}; testlinks={}; invhash={}; total=0; n_tasks=0
    for td in sorted(MGROOT.iterdir()):
        mp=td/"C1/suite_manifest.json"
        if not mp.is_file(): continue
        t=td.name; sm=read_json(mp)
        expected=evalman["task_suites"][t]["methods"]["MG-50"]["suite_sha256"]
        if sm.get("suite_sha256")!=expected: raise ValueError(f"MG manifest hash mismatch for {t}")
        chosen=sm.get("selected_tests",[]); total+=len(chosen); n_tasks+=bool(chosen)
        recs={}
        c1=ROOT/"artifacts/results/rq1_full_36x1"/t/"C1"
        invfiles=set(c1.rglob("*mutant*records.jsonl"))|set(c1.rglob("raw_mutant_records.jsonl"))
        for ip in sorted(invfiles):
            invhash[str(ip.relative_to(ROOT))]=sha(ip)
            for line in ip.read_text(encoding="utf-8-sig").splitlines():
                try: z=json.loads(line)
                except json.JSONDecodeError: continue
                if z.get("mutant_id") and z.get("diff") is not None: recs[z["mutant_id"]]=z
        all_inventories[t]=recs
        for item in chosen:
            fn=Path(item["path"]).name; fp=td/"C1"/Path(item["path"])
            if not fp.is_file() or sha(fp)!=item.get("sha256"): raise ValueError(f"MG test file hash mismatch {t}/{fn}")
            ids=set(item.get("target_mutant_ids",[]))|set(item.get("historical_target_mutant_ids",[]))
            ids.update(x.get("mutant_id") for x in item.get("target_mutant_results",[]) if x.get("mutant_id"))
            fs=set()
            for mid in ids:
                if mid not in recs: raise ValueError(f"missing target diff {t}/{mid}")
                fam=edit_family(recs[mid].get("diff","")); mutfam[(t,mid)]=fam; fs.add(fam)
            testlinks[(t,fn)]={"target_mutant_ids":sorted(ids),"edit_families":sorted(fs),"source_stage":item.get("source_stage","unknown")}
    if (total,n_tasks)!=(50,23): raise ValueError(f"expected 50 MG tests on 23 tasks, found {total}/{n_tasks}")
    target=read_json(F/"generation_and_target_checks.json")["mg_target_mutant_checks"]
    checks=target["successful_check_pairs"]
    famchecks=defaultdict(int); fammutants=defaultdict(set); famtests=defaultdict(set); famtasks=defaultdict(set)
    for (t,fn),rec in testlinks.items():
        for fam in rec["edit_families"]: famtests[fam].add((t,fn)); famtasks[fam].add(t)
    for c in checks:
        t,mid=c["task_id"],c["mutant_id"]
        rec=all_inventories[t].get(mid)
        if not rec: raise ValueError(f"target check missing mutant diff {t}/{mid}")
        fam=edit_family(rec["diff"]); mutfam[(t,mid)]=fam; famchecks[fam]+=1; fammutants[fam].add((t,mid))
    # Join each MG-only unique episode to its supporting MG test and inferred target type.
    mgonly=[e for e in events if e["mg_50_detected"]=="True" and e["vanilla_50_detected"]!="True"]
    eventline=[]; famevents=defaultdict(set); unlinked=[]
    for e in mgonly:
        linked=[]
        for cid in json.loads(e["case_ids"]):
            c=cases.get(cid)
            if not c or c["methods_detected"]!="mutation_guided": continue
            fn=Path(c["test_nodeid"].split("::",1)[0]).name
            item=testlinks.get((e["task_id"],fn))
            if item: linked.append((fn,item))
        fs=sorted({fam for _,x in linked for fam in x["edit_families"]})
        if not fs: unlinked.append(e["event_id"])
        for fam in fs: famevents[fam].add(e["event_id"])
        eventline.append({"event_id":e["event_id"],"task_id":e["task_id"],"domain":domain[e["task_id"]],
          "issue_key":e["issue_key"],"first_target_checkpoint":e["first_target_checkpoint"],
          "supporting_test_files":";".join(sorted({fn for fn,_ in linked})),"inferred_edit_families":";".join(fs),
          "case_ids":";".join(json.loads(e["case_ids"]))})
    if unlinked: raise ValueError(f"MG-only events without linked suite tests: {unlinked}")
    famnames=sorted(set(famtests)|set(famchecks)|set(famevents))
    famrows=[{"inferred_edit_family":f,"retained_test_files_linked":len(famtests[f]),"tasks_linked":len(famtasks[f]),
      "distinct_target_mutants":len(fammutants[f]),"successful_target_test_mutant_checks":famchecks[f],
      "MG_only_confirmed_events_linked":len(famevents[f]),"event_ids":";".join(sorted(famevents[f])),
      "counting_note":"overlap is possible for tests/events linked to multiple families"} for f in famnames]
    write_csv(OUT/"rq3_mutation_edit_family_summary.csv",famrows)
    write_csv(OUT/"rq3_mg50_test_lineage.csv",[{"task_id":t,"test_file":fn,"source_stage":x["source_stage"],
      "target_mutant_count":len(x["target_mutant_ids"]),"target_mutant_ids":";".join(x["target_mutant_ids"]),
      "inferred_edit_families":";".join(x["edit_families"])} for (t,fn),x in testlinks.items()])
    write_csv(OUT/"rq3_mg_only_event_lineage.csv",eventline)
    drows=[]
    for d,ts in domains.items():
        sub=[e for e in events if e["task_id"] in ts]
        mgo=sum(e["mg_50_detected"]=="True" and e["vanilla_50_detected"]!="True" for e in sub)
        vao=sum(e["vanilla_50_detected"]=="True" and e["mg_50_detected"]!="True" for e in sub)
        drows.append({"exploratory_domain":d,"tasks":len(ts),"MG50_added_tests":sum(D[t]["mg_tests"] for t in ts),
          "Vanilla50_added_tests":sum(D[t]["van_tests"] for t in ts),"MG_only_events":mgo,"Vanilla_only_events":vao,
          "net_MG_minus_Vanilla_unique_events":mgo-vao,"shared_MG_Vanilla_events":sum(e["mg_50_detected"]=="True" and e["vanilla_50_detected"]=="True" for e in sub)})
    write_csv(OUT/"rq3_domain_summary.csv",drows)
    reps=[next(x for x in eventline if x["task_id"]==t) for t in ("database_migration","mocked_http")]
    rq3={"suite_audit":{"tasks":36,"added_tests":total,"tasks_with_additions":n_tasks,"suite_hashes_match_eval_manifest":True,"per_test_sha256_verified":True},
      "target_lineage":{"successful_checks":len(checks),"distinct_target_mutants":target["distinct_target_mutants"]},
      "native_mutmut_operator":"null/unavailable; inferred AST edit families used",
      "family_retention_limit":"Candidate denominators per edit family are not recoverable for every generation wave; report retained linked tests, not family-specific retention rates. Overall 174 candidates, 50 retained.",
      "MG_only_events":len(mgonly),"MG_only_events_with_test_lineage":len(eventline),"unlinked_events":unlinked,
      "domain_taxonomy":"exploratory manual taxonomy based on sanitized C1 specifications, not official benchmark metadata",
      "representative_cases":reps}
    (OUT/"rq3_summary.json").write_text(json.dumps(rq3,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")

    # Report.
    L=["# Final Paper Results: Original, Vanilla-50, MG-50","","Scope: final frozen 36-task C1 suites and the manually reconciled 152-event ledger. No tests were generated or rerun and no coding agents were run.","",
      "## RQ1 — Regression detection effectiveness","","Unit: task cluster (n=36). The 10,000 bootstrap replicates resample paired tasks with replacement (seed 20261128); intervals are percentile 95% CIs for the mean task-level episode difference. Paired permutation tests are exact two-sided sign flips over all 2^36 within-task label swaps. Holm adjusts the two MG comparisons.","",
      "| Comparison | Total event difference | Mean/task | 95% CI mean/task | Exact p | Holm p | Better/tied/worse tasks | Cohen dz |","|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name,s in RQ1.items():
        L.append(f"| {name} | {s['total_difference']:+d} | {s['mean_per_task']:+.3f} | [{s['bootstrap_95ci_mean'][0]:+.3f}, {s['bootstrap_95ci_mean'][1]:+.3f}] | {s['exact_permutation_p']:.4f} | {s['holm_adjusted_p']:.4f} | {'/'.join(map(str,s['tasks_MG_better_tied_worse']))} | {s['cohens_dz']:.3f} |")
    L += ["","The 152-event ledger gives Original 112 (73.68%), Vanilla-50 130 (85.53%), and MG-50 134 (88.16%). Unique-event partition: 112 shared, 22 MG-only vs Vanilla-50, 18 Vanilla-only vs MG-50. These rates are conditional on the confirmed three-method event union; 32 effective candidate observations remain inconclusive and are excluded, so the rates are not absolute recall over all true regressions.","",
      "This is an equal-added-test-count comparison (50 per generated method), not an equal-generation-budget comparison; generation calls and tokens differ, so do not interpret the estimate as an isolated causal effect of mutation guidance.","",
      "## RQ2 — Mutation score and coverage","","Spearman correlations use 36 task-level observations. Primary outcome: MG-only unique confirmed episodes vs Vanilla-50; secondary outcome: MG total confirmed episodes.","","| Outcome | Predictor | Spearman rho |","|---|---|---:|"]
    for c in correlations: L.append(f"| {c['outcome']} | {c['predictor']} | {c['spearman_rho']:.3f} |")
    L += ["",f"Coverage-controlled exploratory OLS (controls: MG line coverage, MG branch coverage, checkpoint-pair count): R2 changes from {reduced['r2']:.3f} to {full['r2']:.3f} when adding MG mutation score (delta R2={full['r2']-reduced['r2']:.3f}; F(1,{df2})={Fstat:.3f}, p={f_survival(Fstat,1,df2):.4f}). This does not show a statistically detectable incremental association at conventional levels, and it is not causal; outcome counts are sparse and tasks heterogeneous.","",
      "Contrasting cases: mvvault has 68.05% MG mutation score, 15.71% line coverage, 2.38% branch coverage, and 4 MG-only episodes; eve_market_tools has 22.00% mutation score, 91.20% line coverage, 85.71% branch coverage, and 0 MG-only episodes. These illustrate why coverage and mutation score are not interchangeable; they are not causal evidence.","",
      "## RQ3 — Mutation edit family and task domain","","The final MG suite audit verified 50 generated tests across 23 tasks, per-file SHA-256 hashes, and suite hashes against the evaluation manifest. There are 69 successful target test-mutant checks over 64 distinct surviving mutants. Native mutmut operator labels are unavailable; edit groups below are inferred AST edit families.","",
      "| Inferred edit family | Retained tests linked | Distinct target mutants | Successful target checks | MG-only episodes linked |","|---|---:|---:|---:|---:|"]
    for r in famrows: L.append(f"| {r['inferred_edit_family']} | {r['retained_test_files_linked']} | {r['distinct_target_mutants']} | {r['successful_target_test_mutant_checks']} | {r['MG_only_confirmed_events_linked']} |")
    L += ["","The event and family counts are lineage links and may overlap. Candidate denominators by edit family are incomplete, so family-specific retention rates cannot be calculated; overall generation yielded 50 retained tests from 174 candidates.","",
      "| Exploratory domain | Tasks | MG tests | Vanilla tests | MG-only events | Vanilla-only events | Net MG gain |","|---|---:|---:|---:|---:|---:|---:|"]
    for r in drows: L.append(f"| {r['exploratory_domain']} | {r['tasks']} | {r['MG50_added_tests']} | {r['Vanilla50_added_tests']} | {r['MG_only_events']} | {r['Vanilla_only_events']} | {r['net_MG_minus_Vanilla_unique_events']:+d} |")
    L += ["","Domain labels are manual exploratory classifications from sanitized C1 specifications, not official benchmark labels.","",
      "Two linked examples: database_migration test test_auto_increment_requires_pk.py exposed one C5 error-handling episode; mocked_http test test_template_literal_after_expression.py is linked to multiple template/request episodes across later checkpoints. Both show a specific suite behavior, not that the associated mutant type caused the regression.","",
      "## Reproducibility files","","- rq1_task_paired_differences.csv and rq1_statistics.json",
      "- rq2_task_metrics.csv, rq2_correlations.csv, and rq2_statistics.json",
      "- rq3_mg50_test_lineage.csv, rq3_mutation_edit_family_summary.csv, rq3_domain_summary.csv, rq3_mg_only_event_lineage.csv, and rq3_summary.json",
      "- analysis_provenance.json records source and output SHA-256 values.","",
      "Interpret all associations as descriptive/inferential analysis on this frozen cohort, not causal evidence."]
    (OUT/"final_paper_results_analysis.md").write_text("\n".join(L)+"\n",encoding="utf-8")
    source=[F/"manual_review_task_paired_results_20261128.csv",F/"manual_review_reconciled_event_clusters_20261128.csv",
      F/"adjudicated_cases.csv",F/"generation_and_target_checks.json",F/"paper_results_freeze_manifest_20261128.json",
      R/"final_three_suite_evaluation_manifest_v2.json",R/"mutation_score_final_three/mg_50_source_verified_v2/task_results.csv",
      R/"coverage_final_three_v2/coverage_task_results.csv",
      ROOT/"config/rq3_task_domain_taxonomy_v1.json"]
    prov={"format":"final-paper-analysis-provenance/v1","date":"2026-11-28",
      "analysis_script_sha256":sha(Path(__file__)),
      "source_sha256":{str(p.relative_to(ROOT)):sha(p) for p in source},
      "mg_suite_manifest_sha256":{str(p.relative_to(ROOT)):sha(p) for p in sorted(MGROOT.glob("*/C1/suite_manifest.json"))},
      "mutant_inventory_sha256":invhash,"outputs_sha256":{},"tests_or_agents_rerun":False,
      "family_classifier":"scripts/run_mutant_family_triage.py; inferred categories, not native mutmut operators"}
    prov["outputs_sha256"]={p.name:sha(p) for p in sorted(OUT.iterdir()) if p.is_file() and p.name!="analysis_provenance.json"}
    (OUT/"analysis_provenance.json").write_text(json.dumps(prov,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps({"out":str(OUT),"RQ1":RQ1,"RQ2":rq2,"RQ3":rq3,"family_rows":famrows,"domain_rows":drows},indent=2,ensure_ascii=False))

if __name__=="__main__": main()
