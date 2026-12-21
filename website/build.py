import random
random.seed(7)
N = 28
days = [("Mo", "20,4 GB", None), ("Di", "+ 46 MB", 2), ("Mi", "+ 12 MB", 1), ("Do", "+ 131 MB", 4),
        ("Fr", "+ 38 MB", 2), ("Sa", "+ 0 MB", 0), ("So", "+ 61 MB", 3)]
rows = []
for i, (d, size, n) in enumerate(days):
    if n is None:
        cells = '<i class="c b"></i>' * N
    else:
        new = set(random.sample(range(N), n))
        cells = "".join('<i class="c n"></i>' if k in new else '<i class="c s"></i>' for k in range(N))
    rows.append(f'<div class="vrow"><span class="vd">{d}</span><span class="vc">{cells}</span><span class="vs">{size}</span></div>')
grid = "\n".join(rows)
html = open("template.html", encoding="utf-8").read().replace("{{GRID}}", grid)
open("backupbutsmart/index.html", "w", encoding="utf-8").write(html)
print("ok", len(html))
