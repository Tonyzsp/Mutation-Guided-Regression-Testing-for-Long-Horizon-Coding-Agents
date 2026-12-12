# MG-50 方法说明

本文按本项目当前冻结的 MG-50 实验记录，解释从 C1 mutant 分析到后续 checkpoint 回归事件确认的完整流程。它是项目说明文档，不是论文成稿。

## 实验对象与信息边界

- Cohort：36 个 SlopCodeBench Python 任务，所有新增测试均从 C1 checkpoint 生成。
- 冻结测试套件：官方 C1 base tests 保持不变；MG-50 在整个任务 cohort 中总共新增 50 个测试，分布在 23 个任务上。
- 生成器允许看到：当前任务的 C1 规格、C1 源码、完整合法的 C1 base tests、行为机会 brief，以及通过筛选的 C1 surviving-mutant hints。
- 生成器不能看到：hidden tests、C2 及后续 checkpoint 的代码或规格、未来失败、回归事件标签、reference solution 或 adjudication 结果。
- 扩展生成轮次可以使用此前 C1 候选及其 C1 审查/验证结论来避免重复；这些记录不改变 C1 specification 作为唯一行为 oracle 的地位。
- MG-50 与 Vanilla-50 各有 50 个新增测试，因此是 equal-test-count comparison。实际生成调用和 token 使用不同，不能称为 equal-generation-budget comparison。

## 1. Mutation Analysis & Representative Selection

### 1.1 在 C1 上生成和分类 mutants

对每个任务的 C1 源码，在锁定的容器、依赖和测试入口下运行官方 base tests 与 mutmut。保存源码、测试、环境及命令的 hash 和执行日志。检查 mutmut 执行的子进程确实导入了变异后的源码，否则该条 mutant 结果不能作为有效证据。

mutant 状态分开记录：

| 状态 | 处理方式 |
|---|---|
| killed | C1 base tests 对变异版本产生可归因于变异的失败 |
| survived | mutant 成功应用，且 C1 base tests 仍通过；可进入后续 hint 筛选 |
| invalid | 变异导致语法、导入等问题，不能正常评估 |
| unreachable / not tested | 当前测试未能证明变异代码被执行；不当作 survivor |
| suspected equivalent | 可能没有改变规格要求的外部行为，但不是形式化等价证明 |
| inconclusive | timeout、执行错误、环境或 harness 问题使结论不可靠 |

基线 inventory 中有 22,337 个原始 mutant；21,290 个被分类，另有 1,047 个 inconclusive。初始 C1 base tests 杀死 12,800 个，8,490 个存活。这些数字描述 mutation analysis 的结果，不表示所有 survivor 都适合作为生成提示。

### 1.2 分组并选择代表

为了避免把大量高度相似的变异都送入生成器，先按以下字段把 survivor 归为机械 family：

    task + source file + enclosing function + mutmut operator（若有）或标记为 inferred 的 AST edit kind + normalized AST edit

每个 family 选择 mutant ID 字典序最小的一条作为代表；再按 source file 和 operator/edit kind 分层轮转，每个任务最多选择 16 个代表。没有原生 mutmut operator 时，根据 diff 的 AST 变化给出保守的推断标签，并明确标记为 inferred，不能伪称为 mutmut 原生 operator。

### 1.3 对代表做规格审查

固定 GPT-6 Luna medium 对选出的代表进行 C1-only 语义 triage。只有记录能够说明：

1. 对应哪条明确的 C1 规格；
2. 改变的是哪种外部可观察行为；
3. 什么确定性输入能够触发该行为；
4. 正确实现应返回什么结果；

该 family 才标记为 eligible。若缺少可测试的公开接口、确定性触发条件或可信 oracle，则 deferred；疑似等价或不属于规格范围的则分别标记，不传给生成器。函数级 coverage hit 不能证明变异的精确语句已执行。

## 2. Specification-Grounded Guidance

Mutation-Guided 的想法不是“让模型复现 mutant 的实现差异”，而是用 survivor 提示模型寻找规格明确、base tests 尚未检查的行为。

准备 C1 opportunity brief 时，将 C1 specification 的行为要求与 base tests、已经保留的 C1 生成测试对照，标记可能尚未覆盖的输入和行为边界。Guided prompt 额外附上 eligible mutant 的 ID、diff 和位置。模型需要同时满足：

- 断言只来自 C1 specification；
- 测试通过公开接口观察行为；
- 使用可重复输入和确定性结果；
- 指定的 mutant 与该测试的输入确实相关，而非只因代码位置接近就附会；
- 若现有 survivor 无法支持某个规格行为，就不强行构造测试或 expected output。

因此，specification 决定测试的正确预期，mutant diff 只提供测试机会线索。隐藏测试和未来 checkpoint 均不进入 brief 或模型提示。

## 3. LLM Test Generation

生成模型为 GPT-6 Luna medium，使用 Codex 服务默认解码设置。每个候选文件必须是根目录下的 test_*.py 文件，并且恰好包含一个顶层 pytest 测试函数。模型以结构化 JSON 返回测试文件与 assessment；Guided 候选还要列出其目标 mutant ID。

MG-50 是分阶段扩展后冻结的 cohort。现有记录汇总为：

| 生成阶段 | 候选文件 | 最终保留 |
|---|---:|---:|
| 初始正式批次 + recovery v2 | 81 | 25 |
| C1-only expansion wave 1 | 34 | 12 |
| wave 2 | 10 | 2 |
| wave 3 | 4 | 0 |
| wave 4 | 33 | 8 |
| wave 5 | 7 | 2 |
| wave 6 | 5 | 1 |
| **合计** | **174** | **50** |

50 个冻结测试分布在 23 个任务上。记录中有 166 次确认的生成调用和 1 次状态不明调用；已捕获调用的 token 总量为 5,963,647 input tokens 和 117,009 output tokens。候选审查调用未计入这组生成调用/token 数。MG 与 Vanilla 的调用量、token 量不相同；此处的 50-test 对齐只控制新增测试数量。

扩展轮次只使用 C1 规格、源码、base tests、eligible survivor hints 和既有 C1 候选记录来减少重复。不得用任何 C2+ 代码、后续失败或回归事件选择生成目标或测试。

## 4. Multi-Stage Test Validation

候选测试逐阶段验证；每条未保留候选以**首次失败阶段**作为唯一主要拒绝原因，避免多重计数。

1. **Semantic review：** 采用 method-blind 审查提示。审查者看到候选、C1 规格和合法测试/fixture 信息，不看到 mutation hint、mutant ID 或方法标签。只有断言可从规格直接支持且有确定性公开 oracle 才通过；incorrect 和 uncertain 均不保留。
2. **Structural/safety preflight：** 检查 schema、文件路径、函数结构和测试是否依赖外部网络、时间、随机性或私有实现状态。
3. **Pytest collection：** 确认测试可收集并有稳定的测试标识。
4. **C1 baseline validation：** 将候选与完整 base suite 在未变异的 C1 上执行三次。候选须三次通过，且不能引入超出已记录 C1 baseline failures 的新稳定失败。
5. **Target-mutant verification：** 对目标 mutant 应用精确 diff，在干净 C1 workspace 中重复执行三次。要求原始 C1 三次通过、mutant 版本三次都因测试断言而失败。Timeout、setup error、collection error、环境和基础设施错误不算 kill。
6. **Composite-suite freeze：** 对 base tests 加全部保留的 MG tests 做 C1 验证，冻结 suite manifest、源数据/测试 hash、测试文件 hash 和执行日志。后续 checkpoint 评估不得修改测试断言。

MG-50 候选漏斗如下：

| 阶段 | 进入 | 通过 | 在该阶段首次失败 |
|---|---:|---:|---:|
| Candidate files | — | 174 | 0 |
| Semantic review | 174 | 94 | 80 |
| Structural/safety | 94 | 94 | 0 |
| Pytest collection | 94 | 92 | 2 |
| C1 baseline validation | 92 | 77 | 15 |
| Target-mutant verification | 77 | 50 | 27 |

因此，candidate retention rate 是 50 / 174 = 28.7%。第一大淘汰阶段是 semantic review。另一个统计单位是 target checks：冻结审计记录了 69 个成功的 (task, test node ID, mutant ID) 配对检查，涉及 64 个 distinct target mutants。配对检查次数不能和 mutant 个数互换。

## 5. Longitudinal Regression Evaluation

测试生成和冻结全部以 C1 信息完成后，才进行纵向评估。评估覆盖同一组 36 个任务的 160 个适用 task–checkpoint pairs。对每个适用后续 checkpoint，将 C1 冻结的 base-plus-generated suite 运行在目标快照上；任何测试均不因目标 checkpoint 的代码而重写。

失败处理流程：

1. 先与该测试在 C1 的通过记录对照，检查失败是否能在目标 checkpoint 稳定复现；
2. 对合格的测试失败按精确 test ID 重复三次；
3. 将测试、源/目标规格、C1 到目标的代码差异、失败日志及三次复现证据交给固定 adjudication 流程；
4. 将结果判为 confirmed regression、规格变化、测试问题、环境/基础设施问题或 inconclusive；
5. 对同一行为在同一任务中的重复测试命中和后续 checkpoint 持续失败进行 event matching / 去重，按事件而非失败次数计数。

三组方法的检测率使用共同确认事件并集作为分母：

    Detection Share(method) = 该方法检测到的 confirmed unique episodes / Original、Vanilla-50、MG-50 confirmed episodes 的去重并集

这表示方法在**已观察并确认的事件并集**中的占比，不等于对 benchmark 全部真实回归的绝对 recall。报告时应单独保留 inconclusive cases；不能将它们静默算成已检测或未检测事件。

## 实际示例：mocked_http 模板后缀回归

C1 规格支持 raw-string template expression，并要求 reply_http 的 body 模板被渲染。最终冻结的 MG 测试在本地 mock server 上配置：

~~~text
{{ `prefix` }}-suffix
~~~

测试发起 GET /literal-suffix，检查 HTTP 状态码为 200，响应文本为 prefix-suffix。

这个测试关联到 C1 survivor hmock.x_render__mutmut_36。其变异 diff 把模板尾部文字的拼接从正常的空字符串 join 改为以 XXXX 为分隔符拼接，因此该测试能通过公开 HTTP 响应暴露这一类输出错误；target audit 记录了三次成功 kill。

在纵向评估中，该测试在 C1 三次通过、在 C5 三次失败。失败表现为模板解析后 HTTP handler 关闭连接。C5 specification 没有取消 raw-string 模板行为；adjudication 记录认为 C5 新增的模板表达式解析分支与可重复失败相符，并将其判为 confirmed regression。该观察在统一事件账本中记为 UNION-0093，来源是 MG 新增测试；该事件未被 Original 或 Vanilla-50 检测到。这里的判定依据不只是请求失败，还包括 C1 规格、目标规格未改变该行为、三次复现和目标代码 diff。

## 复现与核对文件

- 最终三组套件和评估协议：artifacts/results/rq1_equal_test_count_50_20261127/experiment_protocol.md
- MG 候选首次失败与阶段统计：artifacts/results/rq1_equal_test_count_50_20261127/mg50_generation_effectiveness_20261128/
- target checks 及生成调用统计：artifacts/results/rq1_equal_test_count_50_20261127/final_three_suite_metrics_20261128/generation_and_target_checks.json
- 冻结测试及 suite hash：artifacts/mg50_final/<task>/C1/suite_manifest.json
- 示例的 C1 specification：data/checkpoints/checkpoint_packages_rq1_full_36x1/mocked_http/C1/specification.md
- 示例的冻结测试：artifacts/mg50_final/mocked_http/C1/generated_tests/test_template_literal_after_expression.py
- 示例的回归判定：artifacts/results/rq1_equal_test_count_50_20261127/final_three_suite_metrics_20261128/adjudicated_cases.csv
- 去重事件账本：artifacts/results/rq1_equal_test_count_50_20261127/final_three_suite_metrics_20261128/manual_review_reconciled_event_clusters_20261128.json

> 口径提示：仓库中的早期摘要曾记录 59 个 distinct target mutants；更新的 generation_and_target_checks.json 记录为 64。引用 target-check 指标时，以更新的机器可读记录为准，并同步修正文档中仍保留的旧数字。
