import json
import sys

us = json.load(open(sys.argv[1], encoding="utf-8"))
for u in us:
    print(f"{u['start']:.1f}-{u['end']:.1f}s merged={u.get('merged', False)} llm={u.get('llm_cleaned', False)}")
    print("  ", u["text"])
