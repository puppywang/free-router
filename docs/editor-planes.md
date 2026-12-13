# VL822 在线保存记录和铺铜复核

**立创 EDA 的 PCB2_2 已按 55 × 55 mm 综合版更新并保存，过孔统一为 18/8 mil。** 新的小孔候选独立保存在本地。版图编号沿用本次导出数组的零基索引。

[交互复核](file:///E:/HomeProject/free-router/runs/live-20261214/main.html#g191) · [保存凭据](file:///E:/HomeProject/free-router/runs/live-20261214/receipt.json) · [更新前源文件](file:///E:/HomeProject/free-router/runs/live-20261214/before.source) · [保存后源文件](file:///E:/HomeProject/free-router/runs/live-20261214/saved.source) · [分层审核](file:///E:/HomeProject/free-router/runs/live-20261214/saved/layered.json) · [原生 DRC](file:///E:/HomeProject/free-router/runs/live-20261214/saved-drc.json)

同一器件布局的[后续离线重布结果](file:///E:/HomeProject/free-router/docs/plane-feedback.md)保留全部元件原位。下方为立创已保存版本的记录。

## 在线结果

工程 `24021a947c3c4abb87168c9975567fa9`，PCB `0042496f7d7ca32c`。为匹配上一轮选定的铜线，CTX9、CTX10 的 X 坐标各增加 22 mil，CV14 减少 24 mil。129 个器件的身份、层面与旋转一致，BOM 导出逐字节相同，网络、规则和铺铜定义保持不变。保存后的文档指纹为 `f671ca7ea73e46e0454258d61d0ba50d4871174ec32c3f462cf8481c258e7d5b`，计算时忽略带时间戳的文档首行。

- 立创重铺铜和保存后再次检查均为 0 项 DRC。104 个网络、1,281 段线、192 个过孔，独立铜图零开路、零悬空。20 对差分的 21 条端点路径换层类型匹配。5 条串联电容 TX 通道全程最大差 0.102258 mm，工程上限 0.127 mm。
- 原始导出 1,292 段，先合并 8 段共线连接。立创把 5 段拆为 10 段，省略 6 段短于 0.07 mil 的微段和 2 段完全包在宽铜里的支线。[归一化明细](file:///E:/HomeProject/free-router/runs/live-20261214/native.json)包含原始请求和预期读回。首轮试写回滚后发现 26 段由编辑器拆分的附加线，按 ID 清除后重新核对原铜线、器件、BOM 和 DRC。最终保存版与复核后的预期图元最大坐标偏差为 0.00005 mil。
- [保存版独立复核](file:///E:/HomeProject/free-router/runs/live-20261214/saved/summary.json)保留默认间距诊断。立创实际非地孔避空为 9.1 mil，默认模型采用 6.05 mil。实际轮廓检查显示 87 个地孔均接通，每层 75 个外圈完整、12 个外圈部分覆盖。核实孔壁接通与外圈完整覆盖是两个独立检查项。使用实测间距复算的栅格诊断在 HSD0− 和 SSRX0+ 各出现一项告警。
- 两版分别用 Freerouting 冻结复核。原始及端点配准导入各报告相同位置的两处 VCC_1V 过孔悬空提示，位于已被宽铜覆盖的支线处。按铜体接触复核，两版均为零违规、零未连。候选验收要求这两组提示的位置、类型、严重度、对象和描述与保存版一致，铜体接触模式必须完全通过。[保存版诊断](file:///E:/HomeProject/free-router/runs/live-20261214/saved-frozen/report.json) · [候选诊断](file:///E:/HomeProject/free-router/runs/live-20261214/small/physical/report.json)

## 后续优化

[求解器](file:///E:/HomeProject/free-router/free_router/fill_fit.py)从真实地铜轮廓和非地孔的避空圆弧恢复间距，检验候选地孔外圈和孔壁。它沿邻孔的净距圆与局部网格搜索，保留连接地孔的出线端点，并约束钻孔间距、热焊盘、回流距离和网络连通性。遇到无法完成的修复，返回输入铜线。启用 `--allow-minimum` 后，可在原规格无法满足条件时使用板规的最小过孔。对于穿过另一极性过孔避空区的差分走线，仅允许同步缩小相互最近的一对信号孔，中心和走线路径保持不变。

| 项目 | 线上保存版 | 离线小孔候选 |
|---|---:|---:|
| 18/8 mil 孔数 | 192 | 179 |
| 15/7 mil 孔数 | 0 | 13 |
| 地孔外圈完整覆盖 | 75/87 | 87/87，按已保存铜面复核 |
| 差分中心线进入异网信号孔避空区 | 13 段 | 0 段，按 9.1 mil 模型 |
| DP12 最远回流孔距 | 24.403 mil | 25.754 mil |
| DP17 最远回流孔距 | 35.993 mil | 35.993 mil |
| TX 全程最大差 | 0.102258 mm | 0.102258 mm |

小孔候选移动 12 个地孔，其中 3 个地孔用较小规格。DP12、DP17、DP19、DP20 共 5 组 P/N 信号过孔同步缩小，10 个信号孔保持原中心。按实际铜面检查，13 个原采样点都落在避空内。按候选孔径测算，中心线跨空为零。走线边缘、实际阻抗和眼图仍需单独验证。DP12 最远回流孔距增加了 1.351 mil，保留上轮 26.755 mil 上限。[孔位与距离](file:///E:/HomeProject/free-router/runs/live-20261214/coverage.json) · [候选铜线](file:///E:/HomeProject/free-router/runs/live-20261214/small/tracks.json) · [求解记录](file:///E:/HomeProject/free-router/runs/live-20261214/small/report.json)

**投板前仍需核实**。DSN 导出包含六个启用铜层，当前立创源文件的物理层厚记录只有四个铜层。此轮保留原有设置，长度复核沿用项目的六层名义层高。U1.77 下保留 9 个散热孔。小孔候选采用板规允许的最小钻孔 7 mil，约 0.178 mm，制板能力和费用待确认，尚未写入立创、重铺或进行原生 DRC。

## 本地复算

从仓库根目录运行以下 PowerShell。此命令只复核本次已导出的离线候选。要另跑新候选，可去掉 `--verify` 并将 `--out` 指向新目录。

```powershell
$ErrorActionPreference='Stop'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
python -Bu -m bench.fit_editor_planes --work runs/live-20261214/saved --source runs/live-20261214/saved.source --layer-z $z --channels $channels --selection runs/exchange-20261213/fresh/refitted-selection.json --reference-gap 12.5 --allow-minimum --check-clearance $jar $prep --parent-physical runs/live-20261214/saved-frozen --out runs/live-20261214/small --verify
```

[命令入口](file:///E:/HomeProject/free-router/bench/fit_editor_planes.py) · [读回精度测试](file:///E:/HomeProject/free-router/tests/test_native_readback.py) · [铺铜回归测试](file:///E:/HomeProject/free-router/tests/test_fill_fit.py)
