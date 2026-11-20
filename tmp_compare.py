import re
# backend routes normalized: replace {..} with *
be = set()
s = open("backend/api.py").read()
for m in re.finditer(r"@(?:router|app)\.(get|post|put|delete|patch)\(\s*[\"']([^\"']+)[\"']", s):
    p = re.sub(r"\{[^}]+\}", "*", m.group(2))
    be.add(p)
# frontend paths from api.ts
fe = set()
s2 = open("frontend/src/lib/api.ts").read()
for m in re.finditer(r"fetchJson[^)]*\(\s*[`'\"]([^`'\"]+)[`'\"]", s2):
    p = m.group(1)
    p = re.sub(r"\$\{[^}]+\}", "*", p)
    # strip query
    p = p.split("?")[0]
    fe.add(p)
# also downloadAuthorized paths are passed in pages; skip for now
print("BACKEND-ONLY (frontend never calls):")
for p in sorted(be - fe):
    print("  ", p)
print("\nFRONTEND-ONLY (no backend route):")
for p in sorted(fe - be):
    print("  ", p)
