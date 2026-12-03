"""Apply gate: refuse a plan that would change or delete anything that is not ours.

    terraform show -json tfplan > plan.json && python3 infra/gate.py plan.json

A managed resource with update/delete (replace = delete+create) passes only if
  - its current tags have azstack-project=wlagent, or
  - it has no tags attribute (sub-resource: role assignment, subnet, DNS link, ...) and its id /
    scope / parent id contains "wlagent", or
  - it is a local-only random_* resource.
Data sources (mode "data") only read and always pass. Creates always pass.
Prints the blocked resources and exits 1.
"""

import json
import sys

PROJECT = "wlagent"


def ours(rc: dict) -> bool:
    if rc["type"].startswith("random_"):
        return True
    before = rc["change"].get("before") or {}
    tags = before.get("tags")
    if isinstance(tags, dict):
        return tags.get("azstack-project") == PROJECT
    ref = " ".join(str(before.get(k) or "") for k in ("id", "scope", "parent_id", "name"))
    return PROJECT in ref


def blocked(plan: dict) -> list[str]:
    out = []
    for rc in plan.get("resource_changes", []):
        if rc.get("mode") == "data":
            continue
        actions = set(rc["change"]["actions"])
        if actions & {"update", "delete"} and not ours(rc):
            out.append(f"{'+'.join(rc['change']['actions'])}  {rc['address']}")
    return out


if __name__ == "__main__":
    bad = blocked(json.load(open(sys.argv[1])))
    if bad:
        print("gate: blocked, these are not tagged azstack-project=wlagent:")
        print("\n".join(f"  {b}" for b in bad))
        sys.exit(1)
    print("gate: ok (no change or delete outside wlagent)")
