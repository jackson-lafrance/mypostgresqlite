import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[1]
RULES = {
    1: "split SELECT conjunctions",
    2: "push single-sided SELECT below join/cross",
    3: "convert cross plus equality SELECT into join",
    4: "push SELECT through rename/UNION/UNION ALL",
    5: "push grouping-key SELECT below GROUP BY",
    6: "push projections toward scans",
    7: "remove no-op projections and collapse adjacent selections/projections",
}


def instrument(source):
    patches = []

    def replace(label, before, after):
        nonlocal source
        if source.count(before) != 1:
            raise RuntimeError(f"Ablation anchor {label!r} no longer matches uniquely; review the current optimizer")
        source = source.replace(before, after, 1)
        patches.append(label)

    def enabled(rule):
        return f"::vql::measurement_ablation::enabled({rule})"

    replace("measurement control", "namespace vql::query::optimizer_detail {", '''#include <cstdlib>

// This block exists only in the generated measurement build.
namespace vql::measurement_ablation {
bool enabled(int rule) {
  static const int disabled = [] {
    const char *value = std::getenv("VQL_ABLATE_RULE");
    if (!value || !*value) return 0;
    if (value[1] != '\\0' || value[0] < '0' || value[0] > '7')
      throw std::invalid_argument("VQL_ABLATE_RULE must be one digit from 0 through 7");
    return value[0] - '0';
  }();
  return disabled != rule;
}
} // namespace vql::measurement_ablation

namespace vql::query::optimizer_detail {''')
    replace("rule 1 SELECT rewrite", '''    split_and(node["condition"], terms);
    Json::Value result = node["child"];''', f'''    if ({enabled(1)}) split_and(node["condition"], terms);
    else terms.push_back(node["condition"]);
    Json::Value result = node["child"];''')
    replace("rule 1 SELECT join-predicate harvesting", '''      optimizer_detail::split_and(node["condition"], terms);
      const optimizer_detail::Names relations''', f'''      if ({enabled(1)}) optimizer_detail::split_and(node["condition"], terms);
      else terms.push_back(node["condition"]);
      const optimizer_detail::Names relations''')
    for side in ("left", "right"):
        replace(f"rule 2 {side} SELECT", f"    if ({side}_only) {{", f"    if ({enabled(2)} && {side}_only) {{")
    replace("rule 3 cross equality", '''    if (op == "cross" &&
        is_equality_condition''', f'''    if ({enabled(3)} && op == "cross" &&
        is_equality_condition''')
    replace("rule 3 late harvesting", '''        (node["child"]["op"] == "join" || node["child"]["op"] == "cross")) {''',
            f'''        (node["child"]["op"] == "join" ||
         ({enabled(3)} && node["child"]["op"] == "cross"))) {{''')
    replace("rule 4 rename", '''  if (op == "rename" && child["child"].isObject() && child["to"].isString()) {''',
            f'''  if ({enabled(4)} && op == "rename" && child["child"].isObject() && child["to"].isString()) {{''')
    replace("rule 4 unions", '''  if ((op == "union" || op == "union_all") && child["left"].isObject() &&''',
            f'''  if ({enabled(4)} && (op == "union" || op == "union_all") && child["left"].isObject() &&''')
    replace("rule 5 grouping keys", '''  if (op == "group_by" && child["keys"].isArray()) {''',
            f'''  if ({enabled(5)} && op == "group_by" && child["keys"].isArray()) {{''')
    replace("rule 6 projections", '''                             const Names &required) {
  if (!node.isObject()''',
            f'''                             const Names &required) {{
  if (!{enabled(6)}) return node;
  if (!node.isObject()''')
    replace("rule 7 no-op removal", '''Json::Value remove_noop_projects(Json::Value node,
                                 const storage::Catalog &catalog) {
  if (!node.isObject()''',
            f'''Json::Value remove_noop_projects(Json::Value node,
                                 const storage::Catalog &catalog) {{
  if (!{enabled(7)}) return node;
  if (!node.isObject()''')
    replace("rule 7 adjacent selections", '''  if (op == "select") {
    child["condition"] = and_condition''',
            f'''  if ({enabled(7)} && op == "select") {{
    child["condition"] = and_condition''')
    replace("rule 7 adjacent projects", '''  if (op == "project" && node["child"]["op"] == "project" &&''',
            f'''  if ({enabled(7)} && op == "project" && node["child"]["op"] == "project" &&''')
    replace("rule 7 older select collapse", '''  if (op == "select" && node["child"]["op"] == "select") {''',
            f'''  if ({enabled(7)} && op == "select" && node["child"]["op"] == "select") {{''')
    return source, patches


def build():
    directory = ROOT / "build/measurements"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "opt-ablation"
    original = ROOT / "lib/optimizer/src/optimizer.cc"
    generated = directory / "optimizer_ablation.cc"
    object_file = directory / "optimizer_ablation.o"
    normal_objects = [ROOT / "build" / p.relative_to(ROOT).with_suffix(".o")
                      for p in sorted((ROOT / "lib").rglob("*.cc")) if p != original]
    normal_objects += [ROOT / "build/tools/common.o", ROOT / "build/tools/opt.o"]
    dependencies = [original, Path(__file__), *normal_objects, *list((ROOT / "lib").rglob("*.h"))]
    if target.exists() and target.stat().st_mtime >= max(p.stat().st_mtime for p in dependencies):
        return target
    source, patches = instrument(original.read_text())
    generated.write_text(source)
    includes = [f"-I{ROOT / 'lib' / module / 'include'}" for module in ("storage", "algebra", "query", "optimizer")]
    cppflags = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "jsoncpp"], text=True))
    libraries = shlex.split(subprocess.check_output(["pkg-config", "--libs", "jsoncpp"], text=True))
    compiler = shlex.split(os.environ.get("CXX", "g++"))
    flags = ["-std=c++20", "-O2", "-Wall", "-Wextra", "-Wpedantic"]
    subprocess.run([*compiler, *flags, *includes, *cppflags, "-c", str(generated), "-o", str(object_file)], check=True)
    subprocess.run([*compiler, *flags, str(object_file), *map(str, normal_objects), *libraries, "-o", str(target)], check=True)
    (directory / "ablation-provenance.json").write_text(json.dumps({
        "source_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
        "generated_source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "patch_sites": patches, "rules": RULES,
        "scope": "Only SELECT splitting/movement is gated. JOIN ON normalization and join-predicate decomposition remain enabled; they are separate from the seven specified SELECT/projection rules.",
        "production_source_modified": False,
    }, indent=2) + "\n")
    return target


def optimize(db, logical, frames, disabled_rule=0, binary=None):
    if disabled_rule not in range(8):
        raise ValueError("disabled_rule must be 0 (all enabled) or 1 through 7")
    path = db.file("json", json.dumps(logical))
    process = subprocess.run([str(binary or build()), "plan", "--db", str(db.db), "--logical", str(path),
                              "--frames", str(frames), "--json"],
                             env=dict(db.env, VQL_ABLATE_RULE=str(disabled_rule)),
                             capture_output=True, text=True, timeout=120)
    if process.returncode:
        raise RuntimeError(process.stderr.strip())
    return json.loads(process.stdout)


if __name__ == "__main__":
    print(build())
