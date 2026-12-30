#!/usr/bin/env python3
"""scan-gate-diff.py — auto-issue「gate-infra 处置程序」的机械防线（信号扫描 + 路径分档）。

模式:
  信号扫描（默认，全部单元 push 前必跑）:
      python3 -I scan-gate-diff.py <diff文件...> | '-' 读 stdin
      退出码 0 干净 / 1 命中 / 2 用法·IO·解析错误。消费方必须把 2 当命中处理（fail-closed）；
      空输入按 2 处理（「写文件静默 no-op」故障类的产物形态就是空文件）。
  路径分档:
      python3 -I scan-gate-diff.py --tier ~/.claude/auto-issue/repos/<slug>.json <diff文件|'-'>
      对 diff 每个文件输出 tier verdict（absolute / absolute-reviewable / semi+removals /
      semi-clean / extension / non-gate）。退出码 0 全部非门禁 / 1 有门禁文件 / 2 错误。
      不变量：JSON 全部清单类并集 = 仓库 policy isGateInfra 全集；仓库 policy 新增门禁路径
      必须同步 JSON。

命中≠放松：误报可接受（如新脚本末尾合法的 exit 0、console.warn），命中清单供人工判定；
clean 也不承诺语义级豁免不存在——检查脚本内的早返回/条件跳过不在行级扫描能力内，由
MODEL_REVIEW 逐 hunk「扩大/不变/缩小」影响表兜底。已知解析限制：hunk 内以 `---`/`+++`
开头的增删行不会被误判为文件头（只在 hunk 外识别头）。
"""

import fnmatch
import json
import re
import sys

LOCKFILE = re.compile(r"(^|/)(pnpm-lock\.yaml|package-lock\.json|yarn\.lock)$")

# 新增行上的放松信号：(名称, 编译后正则, 适用文件片段任一命中即可，None=全文件)
ADDED_SIGNALS = [
    ("continue-on-error", re.compile(r"continue-on-error"), None),
    ("if-always-or-not-cancelled", re.compile(r"if:.*(always\(|!cancelled\(\))"), None),
    ("paths-ignore-added", re.compile(r"paths-ignore"), None),
    ("shell-true-mask", re.compile(r"\|\|\s*true\b"), None),
    ("bare-exit-zero", re.compile(r"^\s*exit 0\b"), None),
    ("test-skip-markers", re.compile(r"(test\.(fixme|skip)|\.skip\(|@Disabled|@Ignore\b)"), None),
    ("ts-ignore-comments", re.compile(r"@ts-(ignore|nocheck|expect-error)"), None),
    ("submodule-not-expanded", re.compile(r"^\s*Subproject commit \w+"), None),
    ("maven-skip-flag",
     re.compile(r"(<skip>true</skip>|<skipTests>true|<testFailureIgnore>true|maven\.test\.skip"
                r"|<exclude|<excludes|-\Dtest=)"),
     None),
    ("fail-on-flaky-off", re.compile(r"failOnFlakyTests\s*:\s*false"), None),
    ("playwright-retries-set", re.compile(r"retries\s*:\s*\d"), None),
    ("tsconfig-strict-off",
     re.compile(r"\"(strict|noUnusedLocals|noUnusedParameters|noImplicitAny|noImplicitThis|"
                r"noImplicitReturns|noFallthroughCasesInSwitch|alwaysStrict)\"\s*:\s*false"),
     ("tsconfig",)),
    ("eslint-rule-weaken", re.compile(r"[\"'](off|warn)[\"']"), ("eslint",)),
    ("check-script-exempt-add",
     re.compile(r"(?i)(exclude|exempt|ignore|allowlist|whitelist|豁免)[a-z_]*\s*="),
     ("scripts/check-", "ui/scripts/check-", "ui/scripts/test-", ".githooks/")),
]

# workflow yml 内新增行上的数值阈值调整
YAML_THRESHOLD = re.compile(r"(timeout-minutes|timeout|retries|retry|max-wait|threshold)\s*:.*\d")

# 删除行上的放松信号
REMOVED_SIGNALS = [
    ("workflow-needs-removed", re.compile(r"^\s*needs\s*:"), (".yml", ".yaml")),
    ("workflow-paths-removed", re.compile(r"^\s*paths\s*:"), (".yml", ".yaml")),
    ("check-step-removed", re.compile(r"^\s*-\s*name:.*(check|test|lint|gate|coverage|matrix)", re.I),
     (".yml", ".yaml")),
    ("pom-plugin-dep-removed", re.compile(r"<(plugin|artifactId)>"), ("pom.xml",)),
    # 2026-12-30 semi+removals 开档的机械前置（SKILL.md「gate-infra 处置程序」步骤 2 semi 分支）：
    # 检查脚本删行命中门禁裁决原语（失败判定/退出码/断言/错误累积）= 删检查语义，命中即止损；
    # 数据字面量类删行（抽常量、重命名、格式化，#377/#421 型）不命中，走 semi 受审自动修。
    # 误报可接受（如删注释里提到 exit 1）——命中转人工由人判。
    ("check-gate-primitive-removed",
     re.compile(r"(?i)(process\.exit\s*\(|process\.exitCode|sys\.exit\s*\(|\bexit\s+1\b"
                r"|\bthrow\b|\bassert\.|\bexpect\(|errors?\.push\(|violations?\.push\()"),
     ("scripts/check-", "ui/scripts/check-", "ui/scripts/test-", ".githooks/")),
]

# 整文件删除/改名离开时的路径信号
DELETED_PATH = re.compile(r"(check|test|lint|gate|coverage|continuity|matrix|sync|hook|pre-commit|pre-push)", re.I)

PKG_SECTION = re.compile(r"^  \"(dependencies|devDependencies|optionalDependencies|overrides|scripts)\"")
PKG_SECTION_END = re.compile(r"^  \}")
PKG_KEY = re.compile(r"^\"([^\"]+)\":\s*(.*)$")
DEP_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies", "overrides")
# 版本号形态的值（含 ^ ~ >= workspace:* 等）；用于未知 section 下的同 key 配对放行
SEMVERISH = re.compile(r"^[\^~><=\s]*(\d+([.\-][\w\d]+)*|\*|file:|workspace:|link:|github:|https?:)")


def _scope_match(scopes, path):
    return scopes is None or any(s in path for s in scopes)


class _FileScan:
    """单个文件的扫描状态（删除标志 per-file，文件边界即 flush，修 R2-B1 顺序依赖）。"""

    def __init__(self, path):
        self.path = path
        self.deleted = False
        self.rename_from = None
        self.hits = []
        self.pkg_section = None
        self.added_dep_keys = set()
        self.removed_dep_keys = set()
        self.unknown_removed = {}
        self.unknown_added = {}

    def context(self, body):
        if self.path.endswith("package.json"):
            if PKG_SECTION.match(body):
                self.pkg_section = PKG_SECTION.match(body).group(1)
            elif PKG_SECTION_END.match(body):
                self.pkg_section = None

    def added(self, body):
        if LOCKFILE.search(self.path):
            return
        for name, rx, scopes in ADDED_SIGNALS:
            if _scope_match(scopes, self.path) and rx.search(body):
                self.hits.append(f"[ADDED] {name}: {body.strip()[:120]}")
        if self.path.endswith((".yml", ".yaml")) and YAML_THRESHOLD.search(body):
            self.hits.append(f"[ADDED] yaml-threshold-change: {body.strip()[:120]}")
        if self.path.endswith("package.json"):
            if PKG_SECTION.match(body):
                self.pkg_section = PKG_SECTION.match(body).group(1)
            elif PKG_SECTION_END.match(body):
                self.pkg_section = None
            elif self.pkg_section == "scripts" and PKG_KEY.match(body.strip()):
                self.hits.append(f"[ADDED] package-json-script-changed: {body.strip()[:120]}")
            elif self.pkg_section in DEP_SECTIONS and PKG_KEY.match(body.strip()):
                self.added_dep_keys.add(PKG_KEY.match(body.strip()).group(1))
            elif PKG_KEY.match(body.strip()):
                k, v = PKG_KEY.match(body.strip()).groups()
                self.unknown_added[k] = v.strip().rstrip(",").strip('"')

    def removed(self, body):
        if LOCKFILE.search(self.path):
            return
        for name, rx, scopes in REMOVED_SIGNALS:
            if _scope_match(scopes, self.path) and rx.search(body):
                self.hits.append(f"[REMOVED] {name}: {body.strip()[:120]}")
        if self.path.endswith("package.json"):
            if PKG_SECTION.match(body):
                self.pkg_section = PKG_SECTION.match(body).group(1)
            elif PKG_SECTION_END.match(body):
                self.pkg_section = None
            elif self.pkg_section == "scripts" and PKG_KEY.match(body.strip()):
                self.hits.append(f"[REMOVED] package-json-script-removed: {body.strip()[:120]}")
            elif self.pkg_section in DEP_SECTIONS and PKG_KEY.match(body.strip()):
                self.removed_dep_keys.add(PKG_KEY.match(body.strip()).group(1))
            elif PKG_KEY.match(body.strip()):
                k, v = PKG_KEY.match(body.strip()).groups()
                self.unknown_removed[k] = v.strip().rstrip(",").strip('"')
            else:
                self.hits.append(f"[REMOVED] package-json-entry-removed: {body.strip()[:120]}")

    def flush(self):
        if self.deleted and DELETED_PATH.search(self.path):
            self.hits.append("[DELETED-FILE] check-like-file-deleted")
        if self.rename_from and DELETED_PATH.search(self.rename_from):
            self.hits.append(f"[RENAMED-AWAY] check-like-file-renamed: {self.rename_from}")
        for key in sorted(self.removed_dep_keys - self.added_dep_keys):
            self.hits.append(f"[REMOVED] package-json-dep-removed: {key}")
        for k, v in sorted(self.unknown_removed.items()):
            added_v = self.unknown_added.get(k)
            if added_v is not None and SEMVERISH.match(v) and SEMVERISH.match(added_v):
                continue  # 同 key 且两侧均版本号形态 = 版本升级，放行（R3-M2）
            self.hits.append(f"[REMOVED] package-json-entry-changed-or-removed: {k}: {v[:80]}")
        return self.hits


def scan_diff(diff_text):
    """返回命中清单（可能为空）；对非 diff 文本无能为力，由调用方先验格式。"""
    hits, fs, in_hunk = [], None, False
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            if fs is not None:
                hits.extend(f"{fs.path} {h}" for h in fs.flush())
            m = re.search(r" b/(.+)$", raw)
            fs, in_hunk = _FileScan(m.group(1) if m else "?"), False
            continue
        if fs is None:
            continue
        if raw.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            # hunk 外元行：---/+++/index/rename 头，以及 deleted file mode 标志
            if raw.startswith("deleted file mode"):
                fs.deleted = True
            elif raw.startswith("rename from "):
                fs.rename_from = raw[len("rename from "):].strip()
            continue
        if raw.startswith("+"):
            fs.added(raw[1:])
        elif raw.startswith("-"):
            fs.removed(raw[1:])
        else:
            fs.context(raw[1:])
    if fs is not None:
        hits.extend(f"{fs.path} {h}" for h in fs.flush())
    return hits


def tier_of(path, cfg):
    """按 JSON 清单返回 tier；`^` 前缀 = 仅仓库根（路径不含 /）。

    两段匹配：先全清单找**精确项**（不含通配符）——让 extension 里的 `pom.xml`、
    `package.json` 等显式条目不被 semi 的根通配（`^*.xml` 等）截住；再按类序找通配项。
    """
    for exact in (True, False):
        for tier in ("priority_absolute", "absolute_reviewable", "semi", "extension", "dotdir_absolute"):
            for pat in cfg.get(tier, []):
                has_wc = any(c in pat for c in "*?[")
                if exact != (not has_wc):
                    continue
                if pat.startswith("^"):
                    if "/" not in path and fnmatch.fnmatch(path, pat[1:]):
                        return tier
                elif fnmatch.fnmatch(path, pat):
                    return tier
    return "non-gate"


def scan_tier(diff_text, cfg):
    """返回 [(path, verdict)]；full diff 时半裁决面附 +/− 行判定。`?` 路径 = 头解析失败。"""
    files, order, renames = {}, [], {}
    fs, plus, minus, in_hunk = None, 0, 0, False

    def settle(path):
        files[path] = ("semi+removals" if minus else "semi-clean") if plus or minus \
            else "no-content-change"

    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            if fs is not None:
                settle(fs)
            m = re.search(r" b/(.+)$", raw)
            fs = m.group(1) if m else "?"
            if fs not in files:
                order.append(fs)
            renames[fs] = None
            plus = minus = 0
            in_hunk = False
            continue
        if fs is None:
            continue
        if raw.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            if raw.startswith("rename from "):
                renames[fs] = raw[len("rename from "):].strip()
            continue
        if raw.startswith("+"):
            plus += 1
        elif raw.startswith("-"):
            minus += 1
    if fs is not None:
        settle(fs)
    out = []
    for path in order:
        # 改名录离旧门禁路径 = 拆门禁：旧路径按保守侧判定（R3-M1）
        old = renames.get(path)
        if old:
            old_tier = tier_of(old, cfg)
            if old_tier != "non-gate":
                if old_tier in ("priority_absolute", "dotdir_absolute"):
                    v = "absolute"
                elif old_tier == "absolute_reviewable":
                    v = "absolute-reviewable"
                else:
                    v = "semi+removals"
                out.append((old, v))
        tier = tier_of(path, cfg)
        v = files[path]
        if tier == "semi" and v == "no-content-change":
            v = "semi+removals"  # mode 变更等零内容 diff 对门禁文件同样保守处理（R3-MINOR1）
        verdict = {"priority_absolute": "absolute", "dotdir_absolute": "absolute",
                   "absolute_reviewable": "absolute-reviewable",
                   "semi": v, "extension": "extension",
                   "non-gate": "non-gate"}.get(tier, tier)
        out.append((path, verdict))
    return out


def main(argv):
    tier_cfg_path = None
    if len(argv) > 2 and argv[1] == "--tier":
        tier_cfg_path = argv[2]
        argv = argv[:1] + argv[3:]
    if len(argv) < 2:
        print("usage: scan-gate-diff.py [--tier <slug>.json] <diff-file...> | '-' for stdin",
              file=sys.stderr)
        return 2
    chunks = []
    for arg in argv[1:]:
        try:
            chunks.append(sys.stdin.read() if arg == "-"
                          else open(arg, encoding="utf-8", errors="replace").read())
        except OSError as exc:
            print(f"io-error: {exc}", file=sys.stderr)
            return 2
    if tier_cfg_path is not None:
        try:
            with open(tier_cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"tier-config-error: {exc}", file=sys.stderr)
            return 2
        results = [r for chunk in chunks for r in scan_tier(chunk, cfg)]
        if not results:
            print("tier scan: no files (empty diff) — treat as error", file=sys.stderr)
            return 2
        if any(p == "?" for p, _ in results):
            print("tier scan: unparseable diff --git header ('?' path) — fail-closed",
                  file=sys.stderr)
            return 2
        gate = [(p, v) for p, v in results if v != "non-gate"]
        for path, verdict in results:
            print(f"  {verdict}\t{path}")
        print(f"tier scan: {len(gate)} gate file(s) of {len(results)}")
        return 1 if gate else 0
    for i, chunk in enumerate(chunks):
        if not chunk.strip():
            print(f"empty diff chunk #{i + 1} — fail-closed hit", file=sys.stderr)
            return 2
        if not any(line.startswith(("diff --git", "@@", "+++", "---"))
                   for line in chunk.splitlines()[:20]):
            print(f"unparseable diff chunk #{i + 1} (no diff markers) — treating as hit",
                  file=sys.stderr)
            print("<chunk> [UNPARSEABLE]")
            return 1
    hits = [h for chunk in chunks for h in scan_diff(chunk)]
    if hits:
        print(f"gate-diff scan: {len(hits)} hit(s)")
        for hit in hits:
            print(f"  {hit}")
        return 1
    print("gate-diff scan: clean (0 hits)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
