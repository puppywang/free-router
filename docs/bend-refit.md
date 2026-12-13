# 联合调整共用地孔与重建换层走线

55 × 55 mm 六层 VL822 从空白铜线开始运行，随后在保存的检查点续跑。第 15 阶段把 DP19 在首对过孔处的累计长度差从 0.620050 降到 0.544228 mm。两端各自算到第二对过孔的差值仍约 0.000198 mm。整板峰值仍在 SSRX0，约 0.646131 mm。上述局部指标与端到端长度差分别验收。

[DP19 交互对照](file:///E:/HomeProject/free-router/runs/refit-20261213/main.html#DP19) · [SSRX0 和 DP19 共用地孔](file:///E:/HomeProject/free-router/runs/coupled-20261213/compare.html#DP17) · [最终铜线](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/refitted/tracks.json) · [完整选择记录](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/refitted-selection.json) · [逐阶段重验](file:///E:/HomeProject/free-router/runs/refit-20261213/full.json)

## 两种搜索如何配合

1. [联合求解器](file:///E:/HomeProject/free-router/free_router/joint_fit.py) 根据最近回流点的实际使用关系连接差分对，处理并列最近的地孔。两对的折点、信号孔和可动地孔在一个线性规划中求解。同一个地孔在两组约束中使用相同的位移。程序同时约束外部使用者、焊盘出线、每次换层的双向长度差、不同距离范围内的耦合覆盖和地平面覆盖。地平面检查失败时可固定相应地孔重新求解。没有合格结果时在相同的总迭代预算内将半径依次缩至初始值的 1/4 和 1/16。
2. [折弯重建求解器](file:///E:/HomeProject/free-router/free_router/bend_refit.py) 保留全部过孔及其换层次序。从任意差分过孔两侧沿铜线展开 3 到 8 段，尝试先直后斜、先斜后直或直接拉直。短接后的中间形状可能不满足长度或间距。对每个形状，求解器同步移动两根线在各层的折点，恢复两根线各自原有的端到端长度。每个备选形状的折点位移默认限制在每轴 10 mil，最后再检查相对原始整条路线的双向 24 mil 包络。
3. 原有局部求解器从零位移开始，要求原点可行。本轮通过额外变量将临时形状的长度缺口和间距不足同时纳入搜索。只有该变量到达 1 且原始等式、间距等不等式独立复算通过时，形状才进入铜线复核。最多进行 10 次平行段投影切割，每次最多 640 步。预算用尽或没有合格解时保留父版本。
4. 接受重建需要峰值至少下降 0.005 mm，各换层点从两个方向的局部差均不增加。每根线分别保护标称间距平行段、近邻长度与两倍节距覆盖。三档距离的首次靠近位置、所有回流距离、过孔、层顺序、锁定网络、串联通道和分支继续受检。最后在原尺寸下验证 raw、registered 和 bodies 三种冻结结果。

## 实测范围

| 项目 | 进入该阶段时 | 完成后 |
|---|---:|---:|
| 四轮联合优化，SSRX0 正线首孔到最近地孔 | 28.663 mil | 26.637 mil |
| 四轮联合优化，SSRX0 最远回流 | 35.993 mil | 35.993 mil |
| 重建，DP19 最大局部累计差 | 0.620050 mm | 0.544228 mm |
| 重建，DP19 最短线段 | 3.4825 mil | 5.4700 mil |
| 重建，DP19 直线段数 | 30 | 27 |
| 重建，DP19 单根线端到端长度（含孔壁） | 20.368429 mm | 20.368429 mm |

四轮共用地孔求解合计增加 0.217554 mm 标称间距平行段，两对所测孔距合计缩短 3.452 mil。合计距离是几何指标。后续重建再增加 0.122710 mm 标称间距平行段，22 个回流测点距离逐一保持不变。平行段按每对 P 和 N 中较小的增长量计一次。DP19 原固定方向模型估计最多可改善约 0.01945 mm，改变折弯拓扑后实测改善 0.07582 mm。旧上限只适用于原方向和约束。

[独立线长复算](file:///E:/HomeProject/free-router/runs/refit-20261213/main-audit.json) 覆盖 19 对点对点差分信号，另有 DP20 分支。整板 104 网、192 孔，三种离线冻结检查中违规与未连均为零。五条串联通道中端到端差最大 0.102259 mm，DP20 分支最大 0.773128 mm。导出后实测参考间距最小值 12.502 mil。最终 tracks.json 的 SHA-256 为 `d61545a45b1e642c7a0bb7d962ac8f5eedb6c04379f5659668eee2289e7edfa3`。

[四层合成测试与六层回放](file:///E:/HomeProject/free-router/tests/test_bend_refit.py) 覆盖无项目位号的双换层通道，四层算例的峰值由 0.168336 降至 0.070511 mm。镜像、调换线段顺序、无预算、锁网、只恢复部分约束、伪造父版本和保护参数均有单独检查。四层合成算例用于算法回归。RC4 和 H723 已有快照未检测到适用的共用地孔组合。

两份不同参考间距的 VL822 快照在前一阶段均取得联合优化收益，见 [12.0 mil](file:///E:/HomeProject/free-router/runs/coupled-20261213/auto12.html#DP17) 和 [12.4 mil](file:///E:/HomeProject/free-router/runs/coupled-20261213/joint12.4.html#DP17)。两份快照各尝试 96 个折弯重建候选后均未取得可接受的额外改善。将候选预算扩大至 192 后分别检查了当前生成器枚举出的全部 137、142 个候选，仍未找到合格解。主样本的 96 个候选中有 2 个进入铜线复核。该搜索按峰值排序，在有限预算下可能尚未检查全部差分对。

现有结果保存在本地。U1.77 散热焊盘内原有的 9 个地孔保持原位，需结合板厂工艺评估。在线 LCEDA 的铺铜、编辑器 DRC 和真实阻抗、时延、眼图尚未验证。跨项目无人值守成功率仍待验证。

## 复跑

以下 PowerShell 命令在本机工程根目录执行，依赖已保存的工程输入、层叠、规则及 DRC 引擎。使用全新目录保护已有结果。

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
$job = "runs/refit-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/exchange-20261213'
$joint = 'runs/coupled-20261213'
$prior = 'runs/turn-20261213/fresh'
$common = @('--layer-z', $z, '--channels', $channels)
$refit = @('rebuild-transitions','--refit','--work',"$archive/fresh/coupled-4",
           '--reference-gap','12.5','--check-clearance',$jar,$prep,'--out',"$job/main")

python -B -m free_router.cli @refit @common
if ($LASTEXITCODE -ne 0) { throw "No verified fanout refit" }
python -B -m free_router.cli @refit @common --verify
if ($LASTEXITCODE -ne 0) { throw "Readback mismatch" }
python -B -m bench.transition_view --source "$archive/fresh/coupled-4" --dest "$job/main" `
  --routed "$archive/fresh/routed" @common --out "$job/main.html"
if ($LASTEXITCODE -ne 0) { throw "Independent review failed" }
```

新建完整任务时，沿用上面的变量运行下列命令。`--joint-cycles` 控制联合优化轮数，`--refit-transitions` 在最后启用折弯重建。新任务按 `selection.json` 中的 `selected` 字段读取结果。单独使用 `joint-fit` 时输入一个完整已布通的工作目录，接受与上方重建命令相同的层叠、参考间距、冻结检查和输出参数。

```powershell
python -B -m bench.route_with_returns --work $fixture --source $source @common `
  --reference-gap 12.5 --supply-array 4 --via-size 18 8 --check-clearance $jar $prep `
  --fit-parallel --fit-passes 4 --fit-transitions --transition-passes 4 `
  --exchange-transitions --rebuild-transitions --guard-cycles 4 --joint-cycles 4 `
  --refit-transitions --out "$job/cold"
if ($LASTEXITCODE -ne 0) { throw "Cold routing failed" }
```

重验这次已保存的分阶段任务时，使用下面的命令。新建的完整任务去掉四个续跑选项 `--resumed`、`--resume-joint`、`--retry-joint` 和 `--resume-refit`，并把 `--cold` 指向新的任务目录。验证器会核对各阶段的输入输出、搜索决策、导出铜线、独立复算与父版本哈希。

```powershell
if (-not (Test-Path -LiteralPath $job)) { New-Item -ItemType Directory -Path $job | Out-Null }
python -B -m bench.verify_transition_pipeline --work $fixture --reference $prior @common `
  --exchange "$archive/first" --reconstructed "$archive/second" --guard-reference $archive `
  --joint-reference "$joint/first" --joint-reference "$joint/second" `
  --joint-reference "$joint/third" --joint-reference "$joint/fourth" `
  --resumed --resume-joint --retry-joint --resume-refit --cold "$archive/fresh" `
  --standalone runs/refit-20261213/main --out "$job/checkpoints.json"
if ($LASTEXITCODE -ne 0) { throw "Stage mismatch" }
```
