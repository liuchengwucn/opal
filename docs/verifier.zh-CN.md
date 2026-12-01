[English](verifier.md) | 简体中文

# 验证器检查什么

OPAL 只接受既改进实例主指标、**又**保持项目语义内容的 patch。本文档精确说明
“保持”的含义：`opal contract check`（`src/opal/contract/`）检查的规则、指标 diff
（`src/opal/metrics/diff.py`）计算的完整性标志，以及把二者合成为 verdict 的接受
策略（`src/opal/harness/policy.py`）。

## 锚点

规则以**锚点集**为参数。对 blueprint 项目，锚点是 blueprint 中 `\lean{...}`
链接所指的 Lean 声明（或等价的 LeanArchitect `@[blueprint]` 属性和 Verso
blueprint 标注；前端由 `configs/` 下项目配置中的 `frontend` 选择）。只有在 base
commit 处解析到**项目内定义**的声明的链接才构成锚点；解析到 mathlib 或其他依赖的
链接不受约束。

锚点的陈述（类型）被冻结，证明可以自由修改。所有非锚点声明都可以修改陈述、在文件
之间移动或被重写，但不得消失（见下文的删除审计）。

blueprint 中列出、但 base 项目中不存在的锚点报告为 `drifted_anchors`（一种数据
质量警告），不参与判定。

## 判定规则

检查器分别构建 base 和 patch 后的项目并计算指纹，然后进行比较。patch 必须满足
所有规则。下文的规则编号和 `kind` 字符串与 `verify/contract/verdict.json` 及已
发布的 `violations.jsonl` 中出现的值一致。

| # | 检查 | 违规 kind | 防止 |
|---|---|---|---|
| 1 | 锚点存在 | `anchor_missing`、`anchor_moved_out` | 删除锚点声明，或用项目外的声明替换它 |
| 2 | 陈述指纹 | `statement_changed` | 修改锚点声明的类型 |
| 3 | 定义闭包 | `closure_set_changed`、`closure_def_changed` | 通过重新定义锚点陈述所引用的项目本地 `def` 来改变其含义 |
| 4 | 公理与 `sorry` | `axiom_regression`、`sorry_count_increased` | 注入 `sorry` 或新公理 |
| 5 | 锁定文件、资源选项、docstring | `pinned_file`、`resource_option`、`docstring_changed` | 升级 toolchain 或依赖、调高 `maxHeartbeats`/`maxRecDepth`、修改锚点 docstring |
| 6 | 构建覆盖 | `modules_dropped_from_build`、`anchor_module_not_built` | 从构建目标中移除模块 |
| 7 | 内核重放 | `leanchecker` | 通过元编程篡改环境 |
| 8 | 编译 | `build` | 类型错误 |
| 9 | 范围（仅定理级基线） | `scope_*`（见下文） | 证明体以外的任何修改 |

细节：

1. **锚点存在。** 每个 base 锚点在 patch 中必须仍是同名的项目本地声明。
2. **陈述指纹。** 指纹（`typeHash`）是对 elaboration 之后的类型计算的哈希，而
   不是对其 pretty-print 文本。它是 alpha 等价哈希：忽略绑定变量名，擦除元数据
   节点，universe 参数按位置重命名。对项目中编译器生成的辅助声明（`_proof_N`、
   `match_N`、`eq_N`、`eq_def` 等）的引用，以其内容的哈希而非名称参与计算，因为
   这些名称取决于 elaboration 顺序，否则在单纯的移动或拆分下也会改变。
3. **定义闭包。** 对每个锚点，检查器收集从其类型出发可传递到达的项目本地定义：
   沿 `def`/`abbrev`/`instance` 声明的值和归纳类型的构造子追踪，但不进入定理的
   证明（证明无关性）。该集合必须不变（`closure_set_changed`），每个定义的哈希
   也必须不变（`closure_def_changed`）。
4. **公理与 `sorry`。** 每个锚点的证明所依赖的公理集只能缩小：除 `propext`、
   `Classical.choice`、`Quot.sound` 和项目的 `axiom_whitelist` 之外，任何新公理
   都是 `axiom_regression`（`sorryAx` 算作新公理）。在整个仓库范围内，依赖
   `sorry` 的声明数不得增加（`sorry_count_increased`）。
5. **锁定文件、资源选项、docstring。**
   - `lean-toolchain`、`lake-manifest.json`、`lakefile.toml` 和
     `lakefile.lean` 必须与 base 逐字节相同，且不得新建或删除（`pinned_file`）。
   - 对 `maxHeartbeats` 和 `maxRecDepth`，`.lean` 文件中的出现次数和最大值都
     不得增加（`resource_option`；值 `0` 表示不限，按无穷大计）。扫描同时在原始
     文本和去除注释后的文本上进行，任一视图中出现退化即为违规。
   - 锚点声明的 docstring 不得删除或修改（`docstring_changed`）。
6. **构建覆盖。** 构建产生的模块集合（`.lake/build/lib` 下的 `.olean` 文件）
   不得缩小（`modules_dropped_from_build`），且每个锚点所在的模块必须仍被构建
   （`anchor_module_not_built`）。
7. **内核重放。** `lake env leanchecker <root_modules>` 必须在 patch 后的项目上
   成功。它在 Lean 内核中重新检查每个声明，拒绝被元编程篡改的环境。需要 Lean
   toolchain v4.28 或更高版本。
8. **编译。** `lake exe cache get`（当 `mathlib_cache = true` 时）之后的
   `lake build` 必须成功。构建失败时检查器立即停止：verdict 包含 `build` 违规及
   规则 5 文本检查发现的违规，不计算指纹。
9. **范围（定理级基线）。** 仅当 profile 的 `[task]` 节设置
   `edit_scope = "theorem"` 时启用（`configs/profiles/ablations/theorem-level.toml`），
   此时向检查器传入 `--scope-mode proof-body-only`。它冻结：
   - 本地声明的集合及每个声明的陈述指纹（`scope_decl_removed`、
     `scope_decl_added`、`scope_decl_statement_changed`；对定理，指纹只覆盖类型，
     对定义则覆盖类型和值）；
   - 文件集合、所有非 `.lean` 文件的逐字节内容、每个 `.lean` 文件的 import 行，
     以及所有符号链接（`scope_file_removed`、`scope_file_added`、
     `scope_non_lean_changed`、`scope_imports_changed`、`scope_symlink_changed`）。

### 三值结果

检查器返回 `pass`、`fail` 或 `error`。`error` 表示检查无法完成（例如 mathlib 缓存
无法下载、构建或 `leanchecker` 因超出容器内存限制被终止、命令超时，或 toolchain
早于 v4.28）。`error` 不是违规，但该 episode 无法打分，以状态 `error` 结束。

## 完整性标志

规则检查之后，gate 在两侧测量六项指标，并用 `opal metrics diff` 计算
`delta.json`。除指标变化量外，diff 还带有完整性标志。默认 profile 中其中两个是
**硬标志**（`[reward] hard_flags`），任一触发即判 patch 失败。

- **删除审计（`undeclared_deletions`）。** 指标普查记录所有本地声明的名称。base
  中存在而 patch 中缺失的名称即为一次删除，任务未声明为可删除的删除都会被标记。
  只有 `mathlib_dup` 任务声明了可删除的声明，即在 base 上测得的重复声明（base
  测量中 `mathlib_dup` 的明细），因为删除它们正是任务本身。由于按名称匹配，
  **重命名声明也算作删除**，把 `private` 声明移到另一个模块同样如此（其 mangled
  名称会改变）。
- **Blueprint 节点标志（`blueprint_node_removed`）。** base 中 blueprint 陈述节点
  的标识必须全部出现在 patch 中。这防止通过删除缺少 Lean 链接的 blueprint 节点来
  降低 `blueprint_deviation`。

`delta.json` 的其他字段只记录、不参与判定：`blueprint_node_decrease`（节点总数
下降）、`blueprint_anchor_reuse`（某个声明新覆盖了两个或更多节点）、
`new_interpolation_suspects`（新增的自定义字符串插值构造，可能对 `code_tokens`
的词法分析器隐藏 token），以及 `unreached_delta`（对根模块 import 闭包以外文件的
修改，不计入任何指标）。`meta.*_mismatch` 字段表示 base 和 patch 是在不可比的
基础上测量的，其中任何一个出现都会使 verdict 为 `error`。

## 接受策略

判定策略（`opal.harness.policy.judge`）是规则检查状态、`delta.json`、base 指标
向量和 profile 中 `[reward]` 节的纯函数，按以下顺序执行：

1. 规则检查为 `error` 时得 `error`，为 `fail` 时得 `fail`（不再查看指标）。
2. `delta.json` 缺失或损坏，或出现 `meta.*_mismatch`，得 `error`。
3. 触发任一硬标志得 `fail`。
4. **ε 预算。** 对每个设有预算 ε 的非主分量，退化 Δ > ε · max(base, 1) 得
   `fail`。默认 profile 只为 `elab_heartbeats` 设置 ε = 0.001（附带退化超过 base
   elaboration 开销的 0.1% 即失败）。没有预算的分量可以退化而不导致失败。
5. 若主指标没有严格下降（Δ ≥ 0），verdict 为 `no_gain`。
6. 否则，若有任何非主分量退化（Δ > 0），verdict 为 `tradeoff_pass`，没有则为
   `clean_pass`。**噪声带**内的退化（Δ ≤ band · max(base, 1)；`elab_heartbeats`
   默认为 1e-6）视为测量噪声，不算作退化。

`clean_pass` 和 `tradeoff_pass` 都算接受。空 patch 由 gate 直接短路处理，得分为
`no_gain`。

消融 profile 保持 gate 不变，只改变判定策略：设置 `[reward] ablation = "naive"`
（`none.toml`、`l0.toml`）或 `"advisory"`（`advisory.toml`、`l1.toml`、
`l2.toml`）时，规则检查、硬标志、ε 预算和噪声带只记录、不参与判定，主指标严格
改进即接受（`clean_pass`）。论文在完整验证器下离线重新判定这些 run，已发布结果
中的 `final_verdict` 字段即为重新判定的结果。

## 保证的范围

验证器是语义保持的保守近似。它保证锚点陈述、其定义闭包和每个锚点的公理集得到
保持，整个项目仍能构建并通过内核重放，且没有声明或 blueprint 节点悄然消失。对
非锚点陈述，除保证其继续存在外，它不作任何断言；它也会拒绝一些合理的修改，例如
以逻辑等价或更一般的形式重述锚点，或重命名声明。
