# 成对换孔、共用回流孔与端点出线约束

55 × 55 mm 六层 VL822 从空白布线自动通过 10 个阶段。104 网全通，192 孔，19 对点对点差分线换层对称。相比上一个通过验收的版本，整板最差换层点累计差下降 12.5%。最差项现在是 SSRX0。

[对照上一版](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP12) · [从共同起点看全程](file:///E:/HomeProject/free-router/runs/exchange-20261213/verified.html#DP17) · [最终整板目录](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-3/) · [最终铜线](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-3/tracks.json) · [十阶段复核](file:///E:/HomeProject/free-router/runs/exchange-20261213/guarded-replay.json)

## 量化结果

在每处成对换层点，分别从两端累加至该点的 P、N 有效路径长度，包含已经经过的孔壁长度。下表取两端、各换层点的最大差值。端到端长度差按工程约束另行验收。

| 有换层的点对点差分对 | 共同起点，mm | 上一版，mm | 本版，mm |
| --- | ---: | ---: | ---: |
| [DP17 · SSRX0](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP17) | 0.653279 | 0.653279 | 0.646131 |
| [DP19](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP19) | 0.641964 | 0.641964 | 0.620050 |
| [DP12 · HSD3](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP12) | 0.768055 | 0.738602 | 0.527321 |
| [DP8](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP8) | 0.414048 | 0.414048 | 0.414048 |
| [DP6](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP6) | 0.866568 | 0.479884 | 0.410390 |

- 共同起点为四轮换层优化完成的 `balanced`。旧分支直接重建折弯，本版先交换过孔次序，再重建折弯，最后反复优化地孔和出线。相对共同起点，本版移动了 11 个信号孔和 3 个地孔，标称间距平行段增加 3.303 mm，线段减少 20 段。相对上一版，标称间距平行段增加 0.368 mm，线段增加 6 段，最终共 1295 段。
- 以中心距不超过 12 mil 为首次靠近的判据。与上一版相比，DP12 的 U1.22、U1.23 出线分别从 15.151、19.606 缩至 12.863、12.863 mil。USB3.3 缩短 3.153 mil，**USB3.2 从 113.837 增至 115.294 mil**。DP6 的 CTX1.2、CTX2.2 分别缩短 6.376、0.872 mil。出线保护逐轮约束本分支的父版本，另一分支的局部最优值没有参与约束。
- [最终复算](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-3-audit.json)中五条串联电容发送通道的最大端到端差为 0.102259 mm，工程限值 0.127 mm。DP20 分支单独验收，最差 0.773128 mm，限值 1.27 mm。与上一版相比，44 条端点路径的最大有效长度变化小于 0.000001 mm。
- 22 个回流点均有参考。SSRX0 到最近参考地的最远距离为 35.9926 mil，DP12 为 26.0555 mil。无关非地孔至差分线的最小八边形间距为 12.502 mil，约束值为 12.5 mil。[三种冻结检查](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-3/physical/report.json) raw、registered、bodies 均为零违规、零未连。

## 工具如何决定改动

1. [空板布线](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/routed/report.json)接受了 DP14 与 DP17 的联合改线。[布局阶段](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/layout/report.json)将 CV14 向左平移 24 mil，连同供电走线和接地孔一起调整。[局部联合重布](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/joint/report.json)为 SSRX0− 同时处理 DP19 一侧和 DP14 交叉处。平行段优化和四轮换层优化随后形成共同起点。
2. [exchange-transitions](file:///E:/HomeProject/free-router/free_router/corner_exchange.py)识别带直角与 45° 折弯的成对换层区。在归一化坐标中沿两个轴反转信号孔先后次序，保持网络、极性、换层顺序和端到端长度。局部路径长度满足 `L = Δy + (√2 − 1)Δx + (2 − √2)H`，其中 H 为水平走线总长。先解出 H，再以中心距的四分之一为步长搜索两孔和回流孔位置。宽折弯可拆为两段，保留与另一条线的近距覆盖。主方案中同时移动 8、9 号信号孔与 130 号地孔，最大位移 59.983 mil，低于该阶段的 64 mil 限值。随后用 `rebuild-transitions` 成对重建 DP6 的折弯。
3. [共用地孔](file:///E:/HomeProject/free-router/free_router/shared_stitch.py)按未舍入的实际距离寻找每个回流点最近的地孔，同时考虑通孔焊盘和并列最近点。对依赖同一地孔的其他网络逐个加入距离约束，保护锁定网络和原有地平面覆盖。先优化 SSRX0，再根据新的参考孔位置重新求解 DP19。128 号地孔到 SSRX0+ 的距离从 29.1332 降至 28.6627 mil，到 DP19 一侧的距离从 58.3192 降至 58.2358 mil。190 号地孔同时服务 DP19 和 HSD0+。
4. [端点出线约束](file:///E:/HomeProject/free-router/free_router/launch_fit.py)沿每个端点量到首次靠近对侧走线的距离。按中心距加 0.5 mil、两倍中心距、两倍中心距加 4 mil 三个判据分别限制变化。在求解器内用法向速度和切向裕量引导折点，再用实际走线验收。[独立检查](file:///E:/HomeProject/free-router/bench/audit_launch.py)从端点重建铜线顺序，用点到线段距离和二分法复核。三轮一共核对 60 个读数，均一致。
5. [循环精修](file:///E:/HomeProject/free-router/bench/route_with_returns.py)每轮从上一次验证通过的整板重新识别可动孔。单轮每轴最多移动 24 mil。各轮共享原布线的回流限制，每对局部峰值须至少改善 0.005 mm，且各换层点均不得回退。三轮分别改善 DP17、DP12、DP6，继而两次改善 DP19。第四轮没有合格候选，自动保留第三轮。[选择记录](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-selection.json)列出了各次选择和父版本哈希。

## 适用范围和复现

单独将换孔算法应用到四份此前已有的布线上。四份均来自 VL822。较小参考间距的两个样本使用了拆分折弯，整板峰值仍受 DP6 限制。这里仅列换孔一步，主方案在重建折弯之前运行该步。

| 初始布线 | DP12 累计差，mm | 整板峰值，mm |
| --- | ---: | ---: |
| [12.00 mil](file:///E:/HomeProject/free-router/runs/exchange-20261213/inspect-12.html#DP12) | 0.768055 → 0.440326 | 0.855572 → 0.855572 |
| [12.40 mil](file:///E:/HomeProject/free-router/runs/exchange-20261213/inspect-12.4.html#DP12) | 0.768055 → 0.440326 | 0.874539 → 0.874539 |
| [12.50 mil，前序固定地孔](file:///E:/HomeProject/free-router/runs/exchange-20261213/audit-matrix-fixed.json) | 0.738602 → 0.576429 | 0.738602 → 0.671808 |
| [12.50 mil，上一版](file:///E:/HomeProject/free-router/runs/exchange-20261213/direct-audit.json) | 0.738602 → 0.576429 | 0.738602 → 0.653279 |

本轮从空白铜线跑完[前七阶段](file:///E:/HomeProject/free-router/runs/exchange-20261213/seven.json)，用 `bench.finish_shared --guard-cycles 4` 续跑。原 `selection.json` 保持不变。带出线保护的最终选择写入 `guarded-selection.json`。[只优化共用地孔的对照组](file:///E:/HomeProject/free-router/runs/exchange-20261213/replay.json)从同一个第七阶段出发，DP6 只降到 0.462511 mm，DP19 保持 0.641964 mm。两种末轮模式可独立运行。

[整板复核程序](file:///E:/HomeProject/free-router/bench/verify_transition_pipeline.py)逐级检查父版本、原尺寸冻结检查及三种物理报告。前五阶段与上一版逐文件一致，后五阶段与分别调用 CLI 的六个导出文件、搜索计划和复核数据一致。最终 `tracks.json` 的 SHA-256 为 `01ed74c9110deda2fe045488cbb49fca8c8f92cffd516bd4b448fe6674bc6963`。全套 704 项测试通过。[新增测试](file:///E:/HomeProject/free-router/tests/test_corner_exchange.py)覆盖几何变换、共用孔的并列最近点、锁定、保护范围、出线反例、迭代停止、续跑约束和实板回放。

本版新搜索仅覆盖可识别的局部拓扑，依赖层叠、参考平面与差分约束。图中的改善上限以固定方向、避障边界和回流孔分配为前提。任意多层高速板的无人值守成功率尚未查明。当前为本地候选，未写入在线 LCEDA。U1.77 散热焊盘内原有 9 个地孔保留，需核实板厂工艺。在线重铺铜和编辑器 DRC、真实阻抗、时延、眼图均尚未验证。

## 本机命令

在工程根目录用 PowerShell 执行。以下命令从空白铜线一次运行，使用此次保存的独立样本核对结果。新任务的最终选择在 `$job/cold/selection.json`。若需对现有分阶段结果重验，最后一个验证命令使用 `--resumed` 并把 `--cold` 指向本轮的 `fresh` 目录。

```powershell
$ErrorActionPreference='Stop'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$job = "runs/exchange-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/exchange-20261213'
$prior = 'runs/turn-20261213/fresh'
$common = @('--layer-z', $z, '--channels', $channels)

python -B -m bench.route_with_returns --work $fixture --source $source @common `
  --reference-gap 12.5 --supply-array 4 --via-size 18 8 --check-clearance $jar $prep `
  --fit-parallel --fit-passes 4 --fit-transitions --transition-passes 4 `
  --exchange-transitions --rebuild-transitions --guard-cycles 4 --out "$job/cold"
if ($LASTEXITCODE -ne 0) { throw "Cold routing failed" }

python -B -m bench.verify_transition_pipeline --work $fixture --reference $prior @common `
  --exchange "$archive/first" --reconstructed "$archive/second" --guard-reference $archive `
  --standalone "$archive/guarded-3" --cold "$job/cold" --out "$job/replay.json"
if ($LASTEXITCODE -ne 0) { throw "Checkpoint mismatch" }

python -B -m bench.transition_view --source "$prior/balanced" --alternate "$prior/reconstructed" `
  --through "$archive/first" --through "$archive/second" --through "$archive/guarded" `
  --through "$archive/guarded-2" --dest "$archive/guarded-3" --routed "$prior/routed" `
  @common --out "$job/compare.html"
```

单独使用时可在 `free_router.cli fit-transitions` 后附加 `--shared-returns --protect-launches`。任一开关可独立使用。前者与 `--fixed-ground` 互斥。新算法沿用 `--lock-net` 和候选预算。
