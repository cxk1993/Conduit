
import sys, json
sys.path.insert(0, sys.argv[2])
from node import Node
import cards
from pathlib import Path
n = Node(Path(sys.argv[1])/"I"/"state.sqlite", create=True)
print(json.dumps(cards.issue(n, "乙", "一次校样复核", [("127.0.0.1", 18999)])))
