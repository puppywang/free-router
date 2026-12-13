# 多网重布与差分让位

**55 × 55 mm 六层 VL822 的普通信号盘中孔已清零。** 2026 年 12 月 12 日，立创 EDA 的 PCB2_2 保存后读回 129 个器件、1,469 段走线和 196 个过孔，BOM 未变。[原生 DRC](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit/drc.json) 为 0，[独立铜连通图](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit/summary.json) 未发现开路或悬空。

| 保存阶段 | 普通信号钻孔接触贴片焊盘 | 所有网络合计 | 整板过孔 |
| --- | ---: | ---: | ---: |
| [优化前](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-audit/summary.json) | 22 | 58 | 200 |
| [第一阶段](file:///E:/HomeProject/free-router/docs/fanout-escape.md) | 3 | 32 | 197 |
| [RVD 和 SSRX4](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/treeverified-audit/summary.json) | 1 | 30 | 196 |
| [QPE3 和 HSD3](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit/summary.json) | 0 | 29 | 196 |

每个过孔按实际钻孔圆与同网贴片铜形的接触计一次。剩余 25 个 GND、3 个 VCC_3V3、1 个 VBUS_5V。其中 9 个位于 U1.77 散热阵列。装配时需确认塞孔、填孔及焊接工艺。

## 搜索如何保留高速线质量

`refine --joint-escape` 从几何和连接关系识别两类局部问题。需要已连通的直线走线、分层高度、焊盘铜形和编辑器间距矩阵。搜索受 `--move-limit`、`--slide`、`--joint-budget`、`--lock-net` 和 `--lock-part` 约束。固定器件和受保护的预布线不参与相应移动。找不到通过检查的组合时保留原设计。

- **双端电阻。** 一侧接两端普通网，另一侧接三端分支网。工具联合搜索电阻位置、角度、两个网的过孔及分支接点。实板上 RVD 移动 (−28, +8) mil，角度由 135° 改为 180°，省去一个中转过孔。SSRX4 两根线的顶层弯折同步移动 (+4, −4) mil。
- **三端器件。** 限定为两个普通控制网和独立接地引线的 Q 类封装。按最紧端点的相对长度预算选择器件位置和出线孔，复用原地孔。实板上 QPE3 移动 (−2.5, +15) mil，重新连接 USBPE3、PORT_EN3_N 和地线。HSD3 两根底层线同步横移 −8 mil，并保留调长段。
- **差分约束。** 两根线须同时调整，保持各自的分层路径长度、线宽及换层位置。候选需通过间距、耦合、回流和连通性检查。搜索先按原始铺铜中异网孔的避空尺寸估算影响，实板为 9.10 mil，另留 0.25 mil。保存后再按实际重铺轮廓检查新走线的整个线宽，扣除原有共线出线。SSRX4 的 6 段与 HSD3 的 8 段全部通过，至最近避空边缘的最小余量分别为 1.22 mil 和 1.25 mil。
- **普通路径。** 多步优化共用原始预算，计入孔壁后默认允许增长原长的 5%，最多 1 mm。减少换层时不允许路径或孔壁总长增加。实读共核对 17 个控制网的 37 组端点。下表以 200 孔版为基准。

| 路径 | 实际增长 mm | 上限 mm | 剩余 mm |
| --- | ---: | ---: | ---: |
| U1.43 → RVD.1 | 0.26571 | 0.30943 | 0.04372 |
| PSW3.4 → QPE3.3 | 0.18839 | 0.19841 | 0.01003 |
| QPE3.3 → REN3.2 | 0.31539 | 0.32439 | 0.00901 |

## 本地复现

在仓库根目录用 PowerShell 运行。输入是保存在本机的编辑器快照和独立检查结果。命令只写新的输出目录，不操作在线工程。

```powershell
$case = 'runs/vl822-joint-20261212'
python -B -m free_router refine --work "$case/branchverified-audit" `
  --layer-z runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json `
  --channels runs/vl822-tool-limit-20261212/channels.json `
  --escape-pads --escape-passives --joint-escape --escape-grounds `
  --native-source "$case/branchverified.source" `
  --readback-source "$case/junctionverified.source" `
  --readback-work "$case/junctionverified-audit" `
  --readback-freeze "$case/freeze-junctionverified" `
  --out "$case/joint-escape-local-$(Get-Date -Format yyyyMMdd-HHmmss)"
```

去掉三个 `--readback-*` 参数可生成候选。完整命令的[联合验收报告](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/joint-escape-verified/report.json)中，`readback` 核对原生图元、器件和补丁，走线与过孔坐标最大误差均为 0。在线先移动 RVD，再移动 QPE3。一次重放先处理 QPE3，再处理 RVD，得到相同铜形。

`observed` 用保存后导出的实际焊盘和走线重新计算路径、间距和参考地铜，并校对编辑器间距矩阵。冻结检查的输入快照、DSN 和物理报告均按 SHA-256 绑定。L2、L5 每层各验证 85 个地孔完整孔环及 111 个异网孔避空。[从最终版再运行](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junction-remaining/report.json)没有新候选，退出码 1 表示本次未改动。RGPE1 的可选孔位受间距或回流距离限制，RGPE4 地线还连接远端支路。

## 验收边界

[分层复核](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit/layered.json)通过 20 对、21 组端点和 5 条完整发送通道。25 处回流距离均与起点一致。SSRX0 的未耦合中段为 0，含换层长度差约 0.000004 mm。[HSD0](file:///E:/HomeProject/free-router/docs/branch-refinement.md) 保留一个换层位置告警，镜像连接器两排的路径差约 0.253 和 0.947 mm。

[Freerouting 冻结导入](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/freeze-junctionverified/report.json)线距和孔距违规均为 0。原始导入有 5 组未连、45 个线端和 5 个过孔悬空提示。显式登记同网铜内接触后，仍有 GND、VCC_1V、VCC_3V3 三组未连和 22 个线端提示。回放仅对冻结报告的间距违规设拒绝条件，连通性由独立铜图和立创 DRC 分别检查。实际阻抗、眼图、装配良率仍需实物验证。
