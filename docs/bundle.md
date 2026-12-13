# 差分对联合重布

`free-router bundle` 用于两对差分线分别布通、合到同一块板上却互相挤占通道的场景。它还可以单独调整一对线，或同时搜索最多四对。工具只写新的离线目录。

## 输入和结果

```powershell
python -m free_router bundle --work workdir --source U1 --pair RX_P RX_N --pair D_P D_N --pool first.ses second.ses --out candidate
```

- `--work` 提供原始布局、现有走线、规则、精确 DSN 焊盘。每对在 `floorplan.json` 的 `diff_pairs` 中声明 P/N 和 `max_skew_mm`，另可声明 `width_mil`。在 `net_rules` 中设置对应线宽、铜间距和允许层。当前要求网络铜间距至少达到该对的 `gap_mil`。
- `--source` 是各网络共同的源器件。每条腿只允许两个焊盘。源端和远端的通孔属性须分别匹配。分支、弧线、跨层种子、未知焊盘铜形、线宽不符和偏离焊盘的种子会被拒绝。原板上被替换的线路可以有过孔。
- `--pool` 可给同一布局、同一坐标系下的多个 SES 或 tracks.json。每个种子只贡献满足要求的目标线。其他网络的铜来自当前板。脚位、层序或原点发生变化时须重新导出。种子的原验证结果不会继承到重布候选。
- `--step` 指各段法向偏移的搜索步长，默认 1 mil。`--shift` 限制相对各条原线的法向偏移，默认 60 mil。`--extra` 默认为 10 mil，搜索优先给不同差分对留出额外距离，也允许在瓶颈处缩回规则下限。默认板边余量为 12 mil，按矩形板框计算。
- `--budget` 限制每个布局与种子组合的搜索状态数。最多尝试 16 组种子组合，每组最多 12 个共同区段和 32 个完整候选。搜索失败表示本轮受限搜索没有找到解。
- `report.json` 保存输入摘要、放弃种子的原因、几何阻挡统计、搜索状态、器件绝对位置和最终长度差。`blocked` 记录搜索时碰到该对象的次数。返回 0 时另写包含整板走线与过孔的 `tracks.json`，返回 1 时不写走线。输出目录须为新目录。

## 搜索方法

1. 从起始焊盘整理无分支的走线链。找出各条腿具有相同方向序列的部分，保留两端扇出和调长段，排除出入口线序不同的通道。
2. 把中间每条直线表示为单位法向量和偏移量，连续两条直线相交得到拐点。按整组调整各段偏移，一对内部保持一致的间距。对每条候选直线，利用前后可行偏移范围，先检查所有拐点选择都绕不开的公共线段。
3. 在剩余集合中有界回溯，检查正向延伸、铜间距、焊盘和过孔，整组完成后再检查所有线段，包括种子保留段。分别检查原始线长差和焊盘到焊盘最短铜路径差。命令行另检查整板开路和悬空铜。
4. 检查使用直线胶囊、圆和填充多边形。覆铜、挖空、禁布区、孔间距、器件本体、丝印、阻抗及串扰仍需在编辑器和 SI 流程单独验证。输出只供候选审查。导入时应绑定原始快照，整体应用选中的器件移动和走线，重铺后跑原生 DRC，保存后再读回验证。

## 可选的布局候选

`--relief variants.json` 允许在原布局尝试失败后，按提供顺序试验最多 64 个变体。位移和几何参数均用编辑器 mil。以下示例中 C8 移动 10 mil，工具把原先从固定锚点通往其焊盘的末段重新接到新位置。其余焊盘也要保有有效连接。

```json
[
  {
    "components": {"C8": [0, -10]},
    "vias": {"return": ["GND", 200, 180, 200, 170]},
    "tails": [
      {"net": "CLK", "layer": "Top", "width": 5, "old": [[140, 148], [160, 148]], "to": "C8.1"},
      {"net": "GND", "layer": "Top", "width": 10, "old": [[200, 148], [200, 180]], "from": "C8.2", "to": "return"}
    ]
  }
]
```

`components` 的值是相对位移。过孔按网络、原 X/Y、目标 X/Y 绑定。每条 `old` 逐段匹配原线，省略 `from` 时保留首点。仅一个旧点表示需要新接一条短线。指定的器件位置、过孔和末段候选由调用方提供。工具不会自行移动锁定器件或修改其他已声明差分对。使用前仍需检查原生编辑器内的锁定状态。

## 回流与回归

`free_router.si.return_via_subset(paths, sites, plane_net, plane_layers)` 接受 SI 检查结果中的 `return_paths`、已一起通过几何预检的候选孔位列表、地网名称和已确认接触的参考层集合。返回从零开始的孔位索引。对最多 16 个目标，保持所有候选可实现的最小最坏回流距离，再用集合覆盖求最少孔数。涉及不同参考网络的电容回流不在此计算内。选定后要重做原生预检和铺铜连通验证。

[VL822 55 mm 结果](file:///E:/HomeProject/free-router/docs/vl822-hub-mini-50mm.md) 使用两份分别满足要求的种子，西口四条线最终都在顶层。以下命令在该项目的本地运行目录中复现联合搜索，目录中的私有板数据不进入版本库。

```powershell
Set-Location E:/HomeProject/free-router/runs/vl822-pair-repair-20261212
$pool = '../usb3-hub-mini-live-20261211/verified-55-six'
python -m free_router bundle --work . --source U1 --pair HSD4+ HSD4- --pair SSRX4+ SSRX4- --pool "$pool/p4-inner-l4-guided/route.ses" "$pool/p4-inner-l3-guided/route.ses" "$pool/p4-lock-bottom-north/layered.ses" --relief more-space.json --budget 2000 --extra 12 --out replay-new
```

重布候选包含 196 个过孔。单独的回流步骤再增加 6 个 GND 孔，得到保存版 202 个过孔。单元测试用独立构造的相交通道、旋转布局、不可穿越障碍和不完整种子覆盖算法，运行 `python -m unittest discover -s tests` 即可。
