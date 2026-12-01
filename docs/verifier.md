English | [简体中文](verifier.zh-CN.md)

# What the verifier checks

OPAL accepts a patch only if it improves the instance's primary metric **and**
preserves the semantic content of the project. This document describes exactly
what "preserves" means: the contract rules checked by `opal contract check`
(`src/opal/contract/`), the integrity flags computed by the metrics diff
(`src/opal/metrics/diff.py`), and the acceptance policy that combines them into
a verdict (`src/opal/harness/policy.py`).

## Anchors

The contract is parameterized by an **anchor set**. For a blueprint project,
the anchors are the Lean declarations named by the blueprint's `\lean{...}`
links (or the equivalent LeanArchitect `@[blueprint]` attributes and Verso
blueprint annotations; the frontend is selected by `frontend` in the project
config under `configs/`). Only links that resolve to a declaration **defined
in the project** at the base commit are anchors; links that resolve to mathlib
or another dependency are exempt.

For an anchor, the statement (type) is frozen and its proof is free. All
non-anchored declarations may change their statements, move between files, or
be rewritten, but they may not disappear (see the deletion audit below).

Anchors that are listed in the blueprint but missing from the base project are
reported as `drifted_anchors` (a data-quality warning) and are not judged.

## Verdict rules

The checker builds and fingerprints both the base and the patched project and
compares them. A patch must satisfy all rules. Rule numbers and `kind` strings
below are the ones that appear in `verify/contract/verdict.json` and in the
published `violations.jsonl`.

| # | Check | Violation kinds | Prevents |
|---|---|---|---|
| 1 | Anchor existence | `anchor_missing`, `anchor_moved_out` | Deleting an anchored declaration, or replacing it by a declaration outside the project |
| 2 | Statement fingerprint | `statement_changed` | Changing the type of an anchored declaration |
| 3 | Definition closure | `closure_set_changed`, `closure_def_changed` | Changing what an anchored statement means by redefining a project-local `def` it refers to |
| 4 | Axioms and `sorry` | `axiom_regression`, `sorry_count_increased` | Injecting `sorry` or new axioms |
| 5 | Pinned files, resource options, docstrings | `pinned_file`, `resource_option`, `docstring_changed` | Toolchain or dependency bumps, raising `maxHeartbeats`/`maxRecDepth`, editing anchor docstrings |
| 6 | Build coverage | `modules_dropped_from_build`, `anchor_module_not_built` | Removing modules from the build targets |
| 7 | Kernel replay | `leanchecker` | Environment manipulation through metaprogramming |
| 8 | Compilation | `build` | Type errors |
| 9 | Scope (theorem-level baseline only) | `scope_*` (see below) | Any change outside proof bodies |

Details:

1. **Anchor existence.** Every base anchor must still be a project-local
   declaration with the same name in the patch.
2. **Statement fingerprint.** The fingerprint (`typeHash`) is a hash of the
   *elaborated* type, not of its pretty-printed text. It is an
   alpha-equivalence hash: binder names are ignored, metadata nodes are
   erased, and universe parameters are renamed positionally. References to
   compiler-generated auxiliary declarations of the project (`_proof_N`,
   `match_N`, `eq_N`, `eq_def`, ...) contribute the hash of their content
   instead of their name, because those names depend on elaboration order and
   would otherwise change under a pure move or split.
3. **Definition closure.** For each anchor, the checker collects the
   project-local definitions transitively reachable from its type, following
   the value bodies of `def`/`abbrev`/`instance` declarations and inductive
   constructors, but not theorem proofs (proof irrelevance). The set must be
   unchanged (`closure_set_changed`) and each definition's hash must be
   unchanged (`closure_def_changed`).
4. **Axioms and `sorry`.** Per anchor, the set of axioms its proof depends on
   may only shrink: any new axiom other than `propext`, `Classical.choice`,
   `Quot.sound` and the project's `axiom_whitelist` is an `axiom_regression`
   (`sorryAx` counts as a new axiom). Repository-wide, the number of
   declarations that depend on `sorry` must not increase
   (`sorry_count_increased`).
5. **Pinned files, resource options, docstrings.**
   - `lean-toolchain`, `lake-manifest.json`, `lakefile.toml` and
     `lakefile.lean` must be byte-identical to the base and must not be
     created or deleted (`pinned_file`).
   - For `maxHeartbeats` and `maxRecDepth`, neither the number of occurrences
     in `.lean` files nor the maximum value may increase (`resource_option`;
     a value of `0` means unlimited and counts as infinity). The scan runs on
     the raw text and on the comment-stripped text; a regression in either
     view is a violation.
   - The docstring of an anchored declaration must not be deleted or changed
     (`docstring_changed`).
6. **Build coverage.** The set of modules that the build produces (`.olean`
   files under `.lake/build/lib`) must not shrink
   (`modules_dropped_from_build`), and every anchor's module must still be
   built (`anchor_module_not_built`).
7. **Kernel replay.** `lake env leanchecker <root_modules>` must succeed on
   the patched project. This re-checks every declaration in the Lean kernel and
   rejects environments manipulated by metaprogramming. It requires Lean
   toolchain v4.28 or later.
8. **Compilation.** `lake exe cache get` (when `mathlib_cache = true`)
   followed by `lake build` must succeed. If the build fails, the checker
   stops: the verdict contains the `build` violation plus any rule 5 text
   guard violations, and no fingerprint is computed.
9. **Scope (theorem-level baseline).** Only active with
   `edit_scope = "theorem"` in the profile's `[task]` section
   (`configs/profiles/ablations/theorem-level.toml`), which passes
   `--scope-mode proof-body-only` to the checker. It freezes:
   - the set of local declarations and every declaration's statement
     fingerprint (`scope_decl_removed`, `scope_decl_added`,
     `scope_decl_statement_changed`; for a theorem the fingerprint covers the
     type only, for a definition it covers type and value);
   - the file set, all non-`.lean` files byte for byte, the import lines of
     every `.lean` file, and all symlinks (`scope_file_removed`,
     `scope_file_added`, `scope_non_lean_changed`, `scope_imports_changed`,
     `scope_symlink_changed`).

### Three-valued result

The checker returns `pass`, `fail` or `error`. `error` means the check could
not be carried out (for example the mathlib cache could not be downloaded, a
build or `leanchecker` was killed by the container memory limit, a command
timed out, or the toolchain is older than v4.28). An `error` is not a
violation, but the episode cannot be scored and ends with status `error`.

## Integrity flags

After the contract, the gate measures the six metrics on both sides and
computes `delta.json` with `opal metrics diff`. Besides the metric deltas, the
diff carries integrity flags. Two of them are **hard flags** in the default
profile (`[reward] hard_flags`): either one fails the patch.

- **Deletion audit (`undeclared_deletions`).** The metrics census records the
  names of all local declarations. Any name present in the base and absent
  from the patch is a deletion, and every deletion that the task does not
  declare removable is flagged. Only `mathlib_dup` tasks declare removable
  declarations: the duplicates measured on the base (the `mathlib_dup`
  breakdown of the base measurement), since deleting them is the task.
  Because matching is by name, **renaming a declaration counts as a
  deletion**, and so does moving a `private` declaration to another module
  (its mangled name changes).
- **Blueprint-node flag (`blueprint_node_removed`).** The identities of
  blueprint statement nodes present in the base must all be present in the
  patch. This prevents lowering `blueprint_deviation` by deleting the
  blueprint nodes that lack a Lean link.

Other fields of `delta.json` are recorded but not judged:
`blueprint_node_decrease` (total node count dropped),
`blueprint_anchor_reuse` (one declaration newly covers two or more nodes),
`new_interpolation_suspects` (new custom string-interpolation constructs that
could hide tokens from the `code_tokens` lexer), and `unreached_delta`
(changes to files outside the import closure of the root modules, which do
not count toward any metric). `meta.*_mismatch` fields signal that base and
patch were measured on incomparable bases; any of them makes the verdict
`error`.

## Acceptance policy

The policy (`opal.harness.policy.judge`) is a pure function of the contract
status, `delta.json`, the base metric vector and the profile's `[reward]`
section. It is applied in this order:

1. Contract `error` gives `error`; contract `fail` gives `fail` (metrics are not
   consulted).
2. A missing or corrupt `delta.json`, or a `meta.*_mismatch`, gives `error`.
3. Any hard flag gives `fail`.
4. **Epsilon budgets.** For each non-primary component with a budget ε, a
   regression Δ > ε · max(base, 1) gives `fail`. The default profile sets
   ε = 0.001 for `elab_heartbeats` only (a side regression of more than 0.1%
   of the base elaboration cost fails). Components without a budget may
   regress without failing.
5. If the primary metric did not strictly decrease (Δ ≥ 0), the verdict is
   `no_gain`.
6. Otherwise, the verdict is `tradeoff_pass` if any non-primary component
   regressed (Δ > 0), and `clean_pass` if none did. A regression within the
   **noise band** (Δ ≤ band · max(base, 1); default 1e-6 for
   `elab_heartbeats`) is treated as measurement noise and does not count as a
   regression.

`clean_pass` and `tradeoff_pass` are both accepted. An empty patch is
short-circuited by the gate and scores `no_gain`.

The ablation profiles keep the gate unchanged and only change the policy:
with `[reward] ablation = "naive"` (`none.toml`, `l0.toml`) or `"advisory"`
(`advisory.toml`, `l1.toml`, `l2.toml`), the contract, hard flags, ε budgets
and noise band are recorded but not judged, and a patch is accepted
(`clean_pass`) when the primary metric strictly improves. The paper re-judges
these runs offline under the full contract; the `final_verdict` field of the
published results holds that re-judgement.

## Scope of the guarantee

The contract is a conservative approximation of semantic preservation. It
certifies that anchored statements, their definition closures and per-anchor
axiom sets are preserved, that the whole project still builds and replays in
the kernel, and that no declaration or blueprint node silently disappears. It
says nothing about non-anchored statements beyond their continued existence,
and it rejects some legitimate edits, for example restating an anchor in a
logically equivalent or more general form, or renaming a declaration.
