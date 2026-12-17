# free-router

**VL822 原布局重布已在离线复核中通过。** `route-pairs --plane-source … --plane-full-width` 根据立创铺铜实测值检查差分线边缘与过孔避空。55 × 55 mm 板上 129 个器件保持原位，104 个网络全部接通，20 对差分换层对称。执行 `reinforce-returns` 后共用 195 个 18/8 mil 过孔，最远回流距离为 79.3 mil。候选尚待立创重铺铜和原生 DRC。[算法与复现步骤](https://github.com/puppywang/free-router/blob/master/docs/plane-feedback.md)中的本地算例和交互报告位于 `runs/`，按仓库规则不随源码发布。

**立创 EDA 的 VL822 PCB2_2 已保存并重新读回。** 55 × 55 mm，104 网全通，原生 DRC 为 0，线上保留 192 个 18/8 mil 过孔。按实际 9.1 mil 避空优化后，离线候选使用 13 个 15/7 mil 孔，地孔外圈完整覆盖从 75 个增加到 87 个。小孔候选尚未写入在线工程。[交互对照](file:///E:/HomeProject/free-router/runs/live-20261214/main.html#g191) · [在线复核](file:///E:/HomeProject/free-router/runs/live-20261214/saved/summary.json) · [版本区别、层叠记录和复跑方法](file:///E:/HomeProject/free-router/docs/editor-planes.md)

新增 `bench/tighten_returns.py`，并给 `pareto-fit` 增加 `--margin-goal`。拥有最远回流的差分对会在更严的回流上限下拆掉重布，路由器同时重新放置换层和地孔。这对单独布不通时，脚本根据失败报告中的阻挡统计，把相邻差分对和白名单内的低速线一起放开。VL822 的最远回流从 73.9 mil 降到 56.1 mil，比线上版本的 61.3 mil 短 5.2 mil。最小地孔余量保持 1.692 mil，各差分对长度和长度差不变，冻结 DRC 为零。[做法与结果](docs/joint-returns.md)

新增 `bench/transplant_pairs.py`：从供体布局（例如线上读回）搬入换层更少的差分对，再重布被挤开的铜线。`fit-ground --prune` 改为先删余量不足的地孔。VL822 搬入线上的单层 DP14 并重布 DP17 后，过孔 186 个（线上 192），最小地孔余量 3.022 mil（目标 3），最远回流 55.3 mil（线上 61.3），三项同时达标，冻结 DRC 为零。[做法与结果](docs/pair-transplant.md)

新增 `fit-ground`。只调整地孔，同时优化避空余量、回流距离和过孔数，三项均不变差。在 VL822 最终离线版上，最小地孔余量从 0.103 mil 提高到 1.692 mil，最远回流从 79.3 mil 降到 73.9 mil。信号铜线不动，冻结 DRC 为零。[算法、结果与复跑](docs/ground-fit.md)

新增 `pareto-fit`。在 55 × 55 mm 六层 VL822 上，工具联动差分走线、信号过孔和地孔，104 网全通。相对上轮综合版，5 对换层差分线的 138 项比较中，49 项改善、89 项持平、0 项退步。标称间距平行段合计增加 1.1872 mm。整板最大换层累计差保持 0.6461 mm，地孔额外栅格余量不足从 3 处减至 1 处。另保留 0.6402 mm 的低峰值分支。[交互复核](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP8) · [两版取舍](file:///E:/HomeProject/free-router/runs/pareto-20261214/branches.html#DP17) · [综合版铜线](file:///E:/HomeProject/free-router/runs/pareto-20261214/auto/guard/tracks.json) · [算法、验收与复跑](file:///E:/HomeProject/free-router/docs/pareto-fit.md)

在 55 × 55 mm 六层 VL822 上，`fit-transitions --sweep-vias` 改变差分过孔的净距约束方向，`rebuild-transitions --refit` 可在整段拉长受阻时固定原有短线。SSRX0 换层处的最大累计差从 0.6461 降至 0.6402 mm，DP19 从 0.5442 降至 0.5421 mm。104 网全通。两对的标称间距平行段合计减少 0.2330 mm，保留原方案作为综合基线。[交互对照](file:///E:/HomeProject/free-router/runs/sweep-20261213/main.html#DP17) · [分项复核](file:///E:/HomeProject/free-router/runs/sweep-20261213/comparison.json) · [搜索原理、取舍与复跑命令](file:///E:/HomeProject/free-router/docs/via-sweep.md)

`joint-fit` 可同时调整共用回流孔的两对差分线。`rebuild-transitions --refit` 可改变过孔两侧的折弯形状，再联合恢复 P、N 各自的端到端长度。55 × 55 mm 六层 VL822 的 15 个阶段已分步复核，104 网全通。最后一步将 DP19 换层累计差从 0.6201 降至 0.5442 mm，线段从 30 减至 27，标称间距平行段增加 0.123 mm。整板峰值仍是 SSRX0 的 0.6461 mm。[DP19 对照图](file:///E:/HomeProject/free-router/runs/refit-20261213/main.html#DP19) · [共用地孔](file:///E:/HomeProject/free-router/runs/coupled-20261213/compare.html#DP17) · [最新铜线](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/refitted/tracks.json) · [15 阶段复核](file:///E:/HomeProject/free-router/runs/refit-20261213/full.json) · [算法、适用范围与复跑](file:///E:/HomeProject/free-router/docs/bend-refit.md)

`exchange-transitions` 和 `fit-transitions --shared-returns --protect-launches` 现可联合优化差分孔次序、共用地孔和两端出线。55 × 55 mm 六层 VL822 从空白铜线通过十个阶段，104 网全通，192 孔，19 对点对点换层对称。相比上一版，最差换层点累计差从 0.7386 降到 0.6461 mm，DP6 降到 0.4104 mm。五条串联电容发送通道最大端到端差 0.1023 mm。[两版交互对照](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP12) · [SSRX0](file:///E:/HomeProject/free-router/runs/exchange-20261213/compare.html#DP17) · [最终铜线](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/guarded-3/tracks.json) · [十阶段复核](file:///E:/HomeProject/free-router/runs/exchange-20261213/guarded-replay.json) · [算法、取舍与复跑](file:///E:/HomeProject/free-router/docs/corner-exchange.md)

`rebuild-transitions` 可在固定全部过孔和端到端长度的条件下，跨换层点重新分配调长量，成对合并、重建折弯。55 × 55 mm 六层 VL822 从空白铜线自动完成六个阶段，104 网全通。末轮将最差局部累计差从 0.8666 降至 0.7386 mm，标称间距平行段增加 2.935 mm，减少 26 段走线。四份起始布线均有改善。[交互对照](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP6) · [DP12 出线取舍](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP12) · [最终铜线](file:///E:/HomeProject/free-router/runs/turn-20261213/fresh/reconstructed/tracks.json) · [搜索方法、验收和复跑命令](file:///E:/HomeProject/free-router/docs/turn-transfer.md)

`fit-transitions` 现可在端到端长度不变的条件下，联合调整两条差分线的折点、信号孔和回流孔。55 × 55 mm 六层 VL822 从空板自动跑通 104 网，192 孔，19 对点对点换层对称。最差换层点累计长度差从 1.1300 降至 0.8666 mm，SSRX0 从 0.6718 降至 0.6533 mm。`explain-transitions` 可定位限制改善的孔、短线和间距。[交互复核](file:///E:/HomeProject/free-router/runs/phase-20261213/verified.html#DP6) · [SSRX0](file:///E:/HomeProject/free-router/runs/phase-20261213/verified.html#DP17) · [整板铜线](file:///E:/HomeProject/free-router/runs/phase-20261213/fresh/balanced/tracks.json) · [数据、局限和复跑命令](file:///E:/HomeProject/free-router/docs/transition-balance.md)

`fit-parallel --passes 4` 联合调整差分线两侧的折点，所有轮次共用最初的位移上限。55 × 55 mm 六层 VL822 保持 104 网全通、192 个过孔，9 对同层标称间距平行段合计增加 4.792 mm。四层 RC4 AIO 和 H723 的 USB 接口侧分别增加 1.094、0.755 mm。三板原尺寸冻结检查均为零违规、零未连，112 段固定接点间的路径长度变化均小于 0.000001 mm。[三板交互对照](file:///E:/HomeProject/free-router/runs/parallel-20261213/verified.html) · [VL822 铜线](file:///E:/HomeProject/free-router/runs/parallel-20261213/vl4/tracks.json) · [逐对数据、局部长度差和复跑方法](file:///E:/HomeProject/free-router/docs/parallel-fit.md)

55 × 55 mm 六层 VL822 在 12.50 mil 参考间距下保持 104 网全通。工具自动微调 CV14，随后联合重布 SSRX0、DP14、DP19，联动两个地孔，新增一个地孔。DP12 最远回流从 54.12 降至 26.06 mil，SSRX0 从 59.51 经 53.18 降至 35.99 mil。整板 192 孔，三种离线冻结检查全部通过。[交互对照](file:///E:/HomeProject/free-router/runs/weave-20261213/review-12.5.html) · [三档数据和复跑方法](file:///E:/HomeProject/free-router/docs/joint-return.md) · [布局阶段](file:///E:/HomeProject/free-router/docs/return-guard.md)

`route-pairs --adaptive-reference` 现按网络阻挡关系分组求解，固定电源和锁定对象，可在同布局的两份完整走线间自动择优。55 × 55 mm 六层 VL822 固定布局 12.25 mil 版布通 104 网，相比严格重布少 5 孔、少 4 次点对点换层、整板短 5.248 mm。[两份整板走线](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.25.html#DP14) · [SSRX0](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.25.html#local-2) · [逐对变化、实测与复跑](file:///E:/HomeProject/free-router/docs/regional-reference-fit.md)

`route-pairs --reference-gap 12 --adaptive-reference` 可优先联合调整相邻差分对和可移动的普通信号孔。55 × 55 mm 六层 VL822 的固定布局局部修复后布通 104 网，最小八边形间距 12.101 mil，比严格重布少 5 个孔。固定布局的 12.15 mil 压力测试在两轮失败后自动恢复，最后实测 12.168 mil。[自动布局主方案](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/inspect-auto12.html#envelope) · [SSRX0 局部修复](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/compare-fixed12.html#repair) · [联合移动三孔](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-recovered12p15.html#local-1) · [算法和实测](file:///E:/HomeProject/free-router/docs/joint-reference-fit.md)

`route-pairs` 现在从两端分别优化走到每个换层点时的差分长度差。55 × 55 mm 六层 VL822 的 12 mil 自动布局版布通 104 网，19 对点对点换层对称。9 组成对过孔的最坏累计差从 1.4156 降到 1.1300 mm，SSRX0 从 0.7774 降到 0.6908 mm。全板缩短 1.946 mm，过孔保持 191 个。[DP6 换层点](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#via-DP6-1) · [SSRX0](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#via-DP17-2) · [五组电容错位](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-five12.html#DP17) · [算法、对照与复跑](file:///E:/HomeProject/free-router/docs/prefix-fit.md)

`route-pairs` 现在会自动改变换层附近的走线形状，并重新分配相邻网络共用的回流地孔。55 × 55 mm 六层 VL822 从空板接通 104 网，SSRX0 分层差从 0.7150 mm 降至不足 0.000001 mm，最坏换层点累计差从 1.0782 降至 0.7774 mm。全板最远回流距离从 66.5 缩至 60.2 mil，过孔保持 191 个。[换层点 1](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-auto12.html#via-DP17-1) · [换层点 2](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-auto12.html#via-DP17-2) · [独立复核](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/checked-auto12.json) · [算法与复跑方法](file:///E:/HomeProject/free-router/docs/transition-fit.md)

`route-pairs` 会在整板布通后联合调整差分对两根线的转角、换层孔和可用回流地孔。55 × 55 mm 六层 VL822 的 12 mil 自动布局版从空板接通 104 网，过孔保持 191 个。SSRX0 每根从 35.5913 缩至 34.7707 mm，分层长度差从 0.8019 降至 0.7150 mm。三对合计缩短 2.2055 mm，22 处换层的回流距离 6 处缩短、16 处不变。[交互对照](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-auto12.html#DP17) · [独立复核](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/checked-auto12.json) · [算法、限制与复跑方法](file:///E:/HomeProject/free-router/docs/layer-fit.md)

55 × 55 mm 六层 VL822 从空板自动完成 104 网，191 个过孔。两条普通网各省下一个过孔，工具把这两个孔用于同网参考面回流，最远距离从 82.0 降至 66.5 mil。跨不同参考网络时，工具会同时检查共用电容的每一处换层。四层 H723 和 RC4 AIO 分别接通 58、59 网，20 项接入距离中 8 项缩短，12 项不变。三板均通过离线原尺寸冻结检查。[VL822 回流](file:///E:/HomeProject/free-router/runs/reuse-20261212/layers-auto12.html#returns) · [SSRX0 分层铜长](file:///E:/HomeProject/free-router/runs/reuse-20261212/layers-auto12.html#DP17) · [H723 电源线平移](file:///E:/HomeProject/free-router/runs/feeds-20261213/compare-h.html#feed-C16.1) · [RC4 接入孔](file:///E:/HomeProject/free-router/runs/feeds-20261213/compare-rc.html#feed-C10.1) · [设计取舍、限制与复跑命令](file:///E:/HomeProject/free-router/docs/return-exchange.md)

55 × 55 mm 六层 VL822 横移输入已在 12 mil 差分线至异网非地过孔间距目标下，从空板自动布通 104 网。工具先寻找狭窄出口，接地受阻时只重布实际挡路的信号，高速对改道后再回查临时孔位。自动布局将 CTX9 和 CTX10 各左移 24 mil，最终 191 个过孔，最小圆形边缘间距 12.168 mil，八边形保守间距 12.101 mil。19 对点对点最大长度差 0.001018 mm，镜像分支另计。[自动布局](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-joint12.html#placement-DP19) · [固定布局回查](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-refit12.html#pocket) · [接地重布](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-joint12.html#ground) · [独立复核和复跑方法](file:///E:/HomeProject/free-router/docs/track-pockets.md)

`route-pairs` 在 55 mm 六层 VL822 空板上自动接通 104 网。指定 11 mil 线孔间距，工具在移件失败后将位移从 24 缩至 16 mil，得到 190 个过孔、点对点最大差 0.001018 mm 的候选。镜像 USB-C 分支 DP20 最差长度差从 0.897 降至 0.773 mm。9.35 mil 固定布局对照中，按实际路径筛选后，LED4 需重布的邻网从 12 个降至 1 个，普通信号重试检查减少 39.91%。[自动缩步与移件](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-adaptive11.html#placement-DP19) · [按路径拆线](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-balanced.html#cut) · [独立复核与复跑命令](file:///E:/HomeProject/free-router/docs/path-retry.md)

`route-pairs` 遇到普通网被新生成的回流地孔挡住时，可以让出孔位并重新分配回流。重试时只拆掉发生冲突的普通网，仍有布局预算时比较双方完成后处理的铜线。55 mm 六层 VL822 上行口两颗电容横移 22 mil 的空板，禁止移件时从一网受阻变为 104 网全通。允许调整时，最终过孔从 195 个降至 191 个，最远回流距离从 76.5 降至 49.0 mil。[地孔冲突交互图](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-fixed.html#exchange) · [自动移件结果](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-auto.html#placement-DP19) · [同布局对照与复跑命令](file:///E:/HomeProject/free-router/docs/stitch-exchange.md)

`route-link --clock --auto-refine` 会在两组差分线共用错列通孔连接器时比较中间与外侧通道。器件和两组差分信号孔位置不变，H723 和 RC4 AIO 的两组走线合计分别缩短 11.196 和 11.640 mm。两板从空板复跑分别接通 58、59 网。RC4 的普通网重布使整板多用 5 个过孔。[H723 交互对照](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-h.html#ports) · [RC4 交互对照](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-rc.html#ports) · [算法、取舍与复跑命令](file:///E:/HomeProject/free-router/docs/port-corridor.md)

`route-pairs` 可以在一轮布局调整中同时对齐多组串联电容，普通网受阻时还会按实际铜线冲突计算横向位移。55 mm 六层 VL822 的四种错位空板均自动布通 104 网。两组错位样本从三次布局调整降到一次，六个导出文件与原结果逐字节一致。[叠加错位交互图](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/view-joint.html#placement-DP19) · [对照数据、限制与复跑步骤](file:///E:/HomeProject/free-router/docs/bridge-recovery.md)

`route-pairs` 已能联动调整两层差分转角、成对信号孔和共用地孔。原板 SSRX0 末端这组换层点的最远回流距离从 49.57 降到 38.36 mil，上行口电容偏移的布局从 59.05 降到 49.16 mil。三种布局均保持 104 网全通。可查看[原板本步对比](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/view-vl822.html#corner)、[四步整板对比](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/overall-vl822.html#returns)与[算法、限制和复跑命令](file:///E:/HomeProject/free-router/docs/return-corner.md)。

`route-pairs` 在空板重建后可联动调整地孔、相邻差分线和成对信号孔。55 × 55 mm 六层 VL822 原板的 104 网全部接通，22 个换层点的回流距离都缩短，最远从 88.0 降至 49.6 mil，仍为 191 孔。三种布局均通过三种冻结导入复核。[整板交互对比](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#returns) · [算法、适用边界与复跑步骤](file:///E:/HomeProject/free-router/docs/return-corridor.md)

单独启用地孔重排时，55 mm 六层 VL822 原布局上有 20 处回流距离缩短，最远从 88.0 mil 降至 69.1 mil。过孔总数、所有走线、信号孔与供电孔不变。详见[三种布局的验证和复跑方法](file:///E:/HomeProject/free-router/docs/return-balance.md)与[原板回流孔交互对比](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#returns)。

`route-pairs` 可以根据每轮阻塞情况连续调整多组串联电容或电阻。55 × 55 mm 六层 VL822 在三组电容同时错开约 38 mil 的测试中，工具自动调整六颗电容，接通 104 网。原板复跑未移动器件，走线文件与上版一致。详见[对照结果与复跑方法](file:///E:/HomeProject/free-router/docs/series-alignment.md)、[移件前后交互图](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP19)和[独立复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-triple.json)。

`free-router route-link --clock --auto-refine` 从未布线的扁平 DSN 启动，自动接续 USB、晶振、多点总线与共用开关的差分分支。H723 四层板 58 网全部布通，SI 几何提示从 10 条降到 5 条，最终为 0。原尺寸复跑 0 未连、0 违规。CAN0、CAN2 的六组成对路径按铜接触点复核，最大差值 0.0180 mm。原理图关联的两颗电容仍需核对供电距离。详见[验证方法与适用边界](file:///E:/HomeProject/free-router/docs/switched-trees.md)和[可切换的布线对照](file:///E:/HomeProject/free-router/runs/side-taps-20261212/pipeline.html#CAN2_H)。

RC4 AIO 四层板现已自动接通 59 网，SI 几何提示从 9 条降至 6 条，分支优化后为 0，原尺寸复跑 0 未连、0 违规。工具按开关、电阻排和孔列计算两组差分通道，比较两套布局与两种拆线策略。六组成对路径的最大接触点差为 0.04101 mm。供电方面，U5 至 C22 的铜路变长，五项电容距离仍高于参考值。详见[复跑方法与取舍](file:///E:/HomeProject/free-router/docs/switched-trees.md)、[交互对比](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/rail.html#CAN2_H)和[独立复核](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/review-rail.json)。

新增 [可翻转 USB 接口与晶振联合布局布线](file:///E:/HomeProject/free-router/docs/reversible-link.md)。`free-router route-link --clock` 从原始未布线 DSN 自动布通两块四层板，支持接口断点重试和器件位移上限。两种插入方向的 USB 最大长度差分别为 0.060214 mm 和 0.078628 mm。可查看 [RC4 AIO](file:///E:/HomeProject/free-router/runs/xboard-20261212/rc-final.html) 与 [H723](file:///E:/HomeProject/free-router/runs/xboard-20261212/h-final.html) 的离线铜线。两板仍有 CAN 和 SWCLK 的 SI 提示，文档保留机械孔模型差异和对照结果。

PCB 布局与布线之间的「反馈层」。它分析一块已布局（可选已布线）的板子，输出**带位置、带归因、带验证收益**的问题清单和可持久化的布局规则，交给布局 agent 迭代。

设计背景见 [docs/feedback-router-design.md](docs/feedback-router-design.md)，方案调研见 [docs/autorouting-alternatives-research.md](docs/autorouting-alternatives-research.md)。

当前提供多层全局布线估算、布局建议、联合差分重布和受约束的整板详细布线。分析器读取现有布局和铜皮，运行 PathFinder 协商拥塞算法，估计拥塞、过孔和绕行，并对移动建议做增量重布验证。`free-router bundle` 能从多份布线结果中选取已布通的差分对，联合调整相邻线段，输出局部重布后的整板铜线候选。用法、约束及 VL822 验证见 [差分对联合重布](file:///E:/HomeProject/free-router/docs/bundle.md)。

[差分对联合拆线与回流孔调整](file:///E:/HomeProject/free-router/docs/pair-exchange.md)在 55 × 55 mm 六层 VL822 的原布局和两套扰动布局上，从零走线和过孔自动接通 104 网，冻结 DRC 均为零未连、零违规。相对[首次完整布通的基准](file:///E:/HomeProject/free-router/docs/ground-routing.md)，每套减少 4 个信号过孔，19 对点对点差分的最大对内差降至 0.001018 mm。分支 DP20 的最大差为 0.89671 mm。可在同一视角查看 [DP14](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit.html#DP14) 和 [SSRX0](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit.html#DP17) 优化前后的布线。候选尚待编辑器重铺铜和原生 DRC。

`free-router route-pairs` 可在同一任务中补布点对点差分对和多焊盘普通信号。工具从铜连通图识别开路，按阻挡情况拆线重排，双线联合搜索换层和出线方向。固定布局无法通过时，可自动平移成组的串联电容或电阻，再重布两端。整批验收通过才输出候选。参见[混合布线](file:///E:/HomeProject/free-router/docs/route-pairs.md)和[布局与布线协同优化及独立复核](file:///E:/HomeProject/free-router/docs/layout-relief.md)。

反序通孔排可通过成对错开过孔交换走线顺序。`route-pairs --shorten` 可在已布通板上自动筛选绕行，固定其他网络。`--check-clearance ROUTER DSN_PREP` 让工具在导出前检查三种冻结导入的线距和孔距。详见[换层交叉、自动缩短与 71 网复核](file:///E:/HomeProject/free-router/docs/crossover.md)。

`route-pairs` 现在能从空线重建一端带两排镜像触点的差分对。55 mm 六层 VL822 样本删除全部 20 对差分线和 33 条普通信号后，工具在原布局及两颗电容偏移的布局下均接通 73 网。详见[镜像分支、间接阻挡和移件对照](file:///E:/HomeProject/free-router/docs/mirrored-routing.md)。

[100 网自动重布与独立复核](file:///E:/HomeProject/free-router/docs/outer-routing.md)加入了密集引脚出线预留、三端网络联合重排、单面晶振及开关电源局部布线、四路 30 mil 端口供电。

[102 网自动重布与电源路径复核](file:///E:/HomeProject/free-router/docs/rail-routing.md)增加了两条主电源。工具优先连接去耦支路，合并内层主干，并在其他信号布通后扩宽电源入口。基准工具可从原设计提取允许的 IC 出线宽度，删除原有走线和过孔坐标。

[103 网自动重布与地平面复核](file:///E:/HomeProject/free-router/docs/input-routing.md)加入混合触点电源入口、镜像差分双面搜索、跨网络通道预留及布局重试。55 mm 六层 VL822 两种布局都接通全部非地网络，通孔统一为 18/8 mil。保留了原地网，Freerouting 仍有一组 GND 未连提示。

对已经布通的板，`free-router refine` 按信号完整性告警挑选差分对，核对孔壁长度、换层顺序、串联通道预算及回流路径。可用 Freerouting 生成候选，也可开启 `--joint --control-relief --compact --shunts`，让工具成对寻路、重接相邻控制线、调整无源器件和回流孔。参见[多层差分对精修与验收](file:///E:/HomeProject/free-router/docs/refine.md)和[联合布线、布局调整及立创回读验证](file:///E:/HomeProject/free-router/docs/joint.md)。

`refine --phase --branches` 支持成对过孔移位和镜像连接器多端点优化。`freeze` 可从保存版生成物理检查报告，`refine --repair-clearance` 读取匹配的报告修复微小间距不足。具体用法和 55 mm 六层板复测见[分支优化与物理检查](file:///E:/HomeProject/free-router/docs/branch-refinement.md)。

`refine --escape-pads --escape-passives --escape-grounds` 联合搜索控制线、贴片电阻、供电分支和接地孔。55 mm 六层 VL822 的钻孔与贴片焊盘重叠数由 58 降至 32。详见[扇出与布局联合优化](file:///E:/HomeProject/free-router/docs/fanout-escape.md)。

增加 `--joint-escape` 后，工具会一起移动器件、重接两个控制网，并在保持差分长度和换层位置的前提下调整相邻线对。配合 `--readback-work` 和 `--readback-freeze` 可复核保存后导出的焊盘、路径、实际地铜和冻结导入间距。VL822 的普通信号重叠已清零，剩余 29 个在电源及地网上。详见[多网重布与差分让位](file:///E:/HomeProject/free-router/docs/joint-escape.md)。

## 安装与运行

依赖：Python ≥ 3.10、numpy、Pillow。

```powershell
pip install -e .                      # 或直接在仓库根目录 python -m free_router ...
free-router analyze --work <pcb-flow 工作目录> --out runs/r1
free-router analyze --work <dir> --preroute --out runs/r0        # 只看布局，忽略已有走线
free-router analyze --work <dir> --moves moves.json --out runs/r2 # 先离线应用 agent 的移动再分析
free-router analyze --work <dir> --engine proxy --out runs/r3     # 不跑全局布线，只用 RUDY / 飞线代理（P1 行为）
free-router diff runs/r1 runs/r2                                   # 两轮对比：指标变化、已解决、新增、加重
free-router rules accept --report runs/r1 --ids R1 R3 --floorplan <dir>/floorplan.json  # 采纳规则，写成约束
free-router rules check --work <dir>                               # 列出违反的约束
free-router rules gen --work <dir> [--apply]                       # 按电流和阻抗生成网络规则（线宽、间距、差分对）
free-router analyze --work <dir> --history history.json --out runs/r4  # 跳过试过且无效的移动
free-router si --work <dir> [--ses work/route.ses]                 # 布线后的信号完整性检查（中文报告）
python -m unittest discover -s tests                               # 测试
```

`--work` 指向 easyeda-all-in-one-mcp `pcb-flow` 的工作目录，会自动查找以下文件：

| 文件 | 必需 | 用途 |
|---|---|---|
| `work/board.json` | 是 | 器件、焊盘、网络（`pcb_flow_read_board` 产出） |
| `floorplan.json` | 建议 | 板框、固定器件、网络规则、铺铜平面（GND/电源平面），可选 `analysis` 阈值、`diff_pairs`、`constraints`（已采纳的约束） |
| `work/tracks.json` | 否 | 已布线的走线和过孔；没有则只做布局分析 |
| `work/route.dsn` | 否 | Specctra 导出，提供精确焊盘尺寸和通孔/贴片层信息 |
| `work/sch.json`（或 `sch_geometry.json`） | 建议 | 原理图器件快照：位号、值、位置、引脚位置。提供器件值（区分 2.2uF / 100nF、识别大容量电容），并按「原理图里画在哪个 IC 旁边」判断退耦电容属于谁。MCP 的 `pcb_flow_analyze` 会尽量自动导出 |

也可以用 `--board/--tracks/--floorplan/--dsn/--sch` 分别指定。`--tracks` 还可以直接给自动布线器输出的 Specctra 会话文件（`.ses`，Freerouting / fastroute），不必先导回编辑器，适合比较不同引擎或参数的布线结果（见 [docs/router-engine-trial.md](docs/router-engine-trial.md)）。坐标单位为 mil，保留 EasyEDA Pro 编辑器的坐标原点，y 轴向上。板框无需以原点为中心：读取 DSN / SES 时，优先使用 `floorplan.json` 的 `dsn_offset_x` / `dsn_offset_y`；缺省时用同名焊盘推断平移，旧的居中板数据仍可读取。

## 输出

`--out` 目录下：

- `report.json`：完整结果，字段见下文
- `summary.md`：给 agent 读的精简摘要，包括指标、top-N 问题、建议移动和规则汇总
- `overlay.png`：拥塞热力图叠加问题框和建议移动箭头，适合多模态复核。热力图优先用实际铜皮占用，其次是全局布线利用率，最后是 RUDY 估计
- `rudy.png`、`global.png`：仅在已布线时生成，分别是不含走线的 RUDY 估计和全局布线利用率

`--json` 让命令行只输出一份 JSON 摘要，方便 MCP 工具解析。

### report.json

```jsonc
{
  "meta": {"units": "mil", "board": {"outline", "layers", "planes", "fixed"}, "config", "timing_s"},
  "metrics": {
    "placement": {"crossings", "mst_mm", "rudy_peak", "rudy_overflow", ...},
    "global_route": {"wire_mm", "vias_signal", "vias_plane", "overflow", "overflow_fanout", "overflow_edges",
                     "failed_nets", "util_peak", "vias_by_net_top", ...},   // engine=global 时才有
    "routing":   {"vias", "total_mm", "unrouted", "dangling", "detour_p50/p90", "routed_peak", ...} | null,
    "semantic":  {"decaps_far", "decap_dist_p50_mm", "crystal_dist_max_mm", "diff_worst_skew_mm", ...}
  },
  "issues": [{
    "id": "DL1", "key": "decap_loop:U1",      // id 每轮重新编号；key 跨轮稳定，diff 用它匹配
    "kind": "decap_loop", "severity": 0.0..1.0,
    "region": [x0, y0, x1, y1], "nets": [...],
    "blame": [{"ref", "score", "fixed"?, "why"}],
    "detail": {...},
    "suggestions": [{"action": "move|move_rotate|make_room|delete_copper|routing_setup", "ref", "x", "y", "rot", "dx", "dy",
                     "gain": {"crossings", "mst_mm", "rudy_overflow",                     // 代理指标
                              "gr_overflow", "gr_vias", "gr_wire_mm", "gr_failed"},       // 增量全局布线；负数 = 变好
                     "legal": true, "blocked_by"?, "verified_by": "proxy|global_route", "why", ...}]
  }],
  "rules_proposed": [{"id": "R1", "type": "near|orient|keepout|reserve_channel|diff_pair|plane_fanout", ..., "why",
                      "issue": "DL1"}],                                   // id 每轮重新编号，供 rules accept 选择
  "rules_already_accepted": [{"type", "issue", "constraint": "K3"}],     // 已是约束，不再重复提出
  "constraints": {"accepted", "placement", "routing_rules", "violations", "penalty_mil", "warnings"},
  "rejected_by_constraint": [{"issue", "ref", "to", "why", "in_bundle"?, "violates": [{"constraint", "type", "before_mil", "after_mil"}]}],
  "tabu": [{"issue", "ref", "to", "action": "dropped|demoted", "verdict", "source", "time", "delta"}],
  "suggested_moves": [{"issue", "ref", "value", "from": {"x","y","rot"}, "to": {...}, "delta_mm", "legal", "gain",
                       "group"?, "conflicts_with"?: ["PE1"], "depends_on"?: "U4"}],   // 所有移动建议的扁平视图
  "bundle": {"moves": [{"ref","x","y","rot"}], "detail": [...], "skipped": [{"issue","ref","reason"}],
             "gain": {...}, "legal": true}                                           // 推荐的一组可同时执行的移动
}
```

移动建议里的 `from` 是器件当前位姿；`conflicts_with` 表示同一器件在其他问题里有不同的目标；`depends_on` 表示这个目标是按某器件**当前**位姿算的（例如贴着 U4.3 的退耦电容），如果那个器件也要动，目标会失效。`group` 相同的建议要一起执行（晶振和它的负载电容）。

### 推荐组合（bundle）

agent 通常会跨问题挑几条一起落板。`bundle` 替它做了这一步：

1. 按问题严重度轮流挑：先每个问题各取最好的一条，再取剩下的；
2. 跳过不合法的、器件已被更高优先级建议移动的、收益抵不上布线代价的（退耦和晶振按距离缩短折算收益）；
3. 器件和它的「锚点」可以同时入选：锚点（例如被旋转的 U4）移动后，依附它的目标（U4.3 旁的电容）跟着做刚体变换，标记 `followed`；
4. 每加一组都对整组重新做碰撞检查，最后整组再做一次代理 + 全局布线评估，给出合并收益。

`bundle.moves` 可以原样传给 `analyze --moves`、`pcb_flow_analyze {moves}` 或 `pcb_flow_apply_moves`。

### 问题类型

| kind | 含义 | 建议 / 规则 |
|---|---|---|
| `unrouted` | 同一网络的焊盘没有连在一起，给出最近的缺口 | — |
| `dangling_copper` | 不连任何焊盘的铜皮孤岛 | `delete_copper` |
| `congestion` | 拥塞热点，`detail.source` 为 `routed`（实际铜皮）、`global`（全局布线利用率）或 `rudy`（未跑全局布线时）；按穿过的网络和区域内的器件归因 | 把责任器件移出热点；`reserve_channel` |
| `crossing` | 飞线交叉：两个器件之间的总线「拧麻花」，或某器件交叉特别多 | 旋转；`orient` |
| `pin_escape` | 多脚器件某一侧的扇出带被无关器件占用 | 移出扇出带；`keepout` |
| `decap_loop` | 退耦电容离所属 IC 的电源脚太远（默认 > 3.05 mm，≥ 10 µF 的大容量电容放宽到 4 倍），含铜皮路径长度和过孔数。所属 IC 依次按 `decap_owner` 配置、原理图邻近、PCB 上最近的同网络 IC 判断；最后一种在多个 IC 共用电源轨时只是猜测，严重度降低并在 `owner_guessed` 里列出 | 贴脚的合法位置及旋转；`near` |
| `crystal` | 晶振离 MCU 时钟脚太远，负载电容离晶振太远 | 晶振连同负载电容整组移到时钟脚旁（`group: cluster:Y1`）；`near` |
| `diffpair` | 差分对长度差、耦合率、过孔不对称、同一器件上的对脚不相邻、两条腿上的串联电阻没有并排。CAN/LIN/RS-485 和 USB 全速用宽松的长度差预算（默认 10 mm，见下面「差分对速率」），多点总线不检查长度差，端点全是固定器件时只当作布线约束（严重度 × 0.25） | 串联电阻并排、同向、焊盘顺序一致的移动；`diff_pair` |
| `detour` | 走线长度远大于理想长度；已布线时看实际铜皮（`source: routed`），未布线时看全局布线（`source: global`） | 把器件拉向连接对象 |
| `plane_net_traces` | 有铺铜平面的网络（GND、电源）被布成长走线，通常是自动布线器不知道这个平面，白白占用布线空间和过孔 | `routing_setup`：在 DSN 声明平面，或排除该网络、焊盘短引线加过孔打到平面；`plane_fanout` |
| `si_reference` 等 `si_*` | 已布线时的信号完整性检查：参考平面缺失、跨分割、换层缺回流路径、残桩、差分对换层不对称（见「信号完整性检查」） | — |
| `constraint` | 违反了 `floorplan.json` 里已采纳的约束（见下文），`detail.constraint` 是约束 id，`amount_mil` 是违反量 | 转到允许的角度、贴到指定引脚旁、移出禁布区或通道；已有别的问题在移动该器件时只给 `see_issue` |

### 建议是怎么验证的

每条移动建议分两步验证：

1. **代理粗筛**：在副本上试做，用飞线交叉数、最小生成树线长、RUDY 溢出打分，只保留合法（不与其他器件重叠、不超板框）且有改善的候选。
2. **全局布线复核**：对每个器件得分最高的 `gr_verify_top` 个候选（默认 2 个），只重布受影响的网络，再让邻域协商几轮，得到 `gr_*` 收益（每次约 30–40 ms）。最终按溢出、过孔、线长的顺序重新打分，交叉数只作平手裁决。复核过的建议标记为 `verified_by: "global_route"`。

退耦、晶振和扇出带建议由规则决定，不按收益筛选，但同样附上全局布线收益，方便 agent 权衡；退耦建议还会给出移动前后的距离。退耦建议是按顺序贪心生成的，同一组里的移动不会互相冲突；但不同问题之间的建议仍然可能抢同一个位置，`free-router diff` 和下一轮分析会暴露这种冲突。

## 迭代用法（agent 视角）

1. 读 `summary.md`，挑选采纳的建议和规则：移动写成 `moves.json`，规则用 `free-router rules accept` 写进 `floorplan.json`。
2. 运行 `free-router analyze --moves moves.json`，离线验证，几秒内出结果。
3. 运行 `free-router diff`，查看指标与问题的增减，决定保留还是回退；结论用 `free-router history record` 记下来。
4. 满意后通过 EDA（例如 MCP 的 `pcb_flow_apply_placement` / `pcb_modify_component`）写回，再跑一次真实布线和分析。
5. 之后每轮都带上 `--history`，分析器不再推荐试过且无效的移动。

## 约束（constraints）

分析器提出的规则（`rules_proposed`）默认只是建议。采纳后写进 `floorplan.json` 的 `constraints`，之后每轮都会检查。

```powershell
free-router rules accept --report runs/r1 --ids R1 R3 --floorplan <dir>/floorplan.json   # 按 id 选
free-router rules accept --report runs/r1 --type near orient --floorplan <dir>/floorplan.json  # 按类型选
free-router rules check --work <dir> [--moves moves.json] [--json]                       # 列出违反项和罚分
```

- `rules accept` 先写 `floorplan.json.bak`，再追加到 `constraints` 末尾；其他内容、键顺序、缩进和换行符不变。
- 字段与 `rules_proposed` 相同，可以原样复制，也可以手写。另加 `id`（`K1`…）和 `source`（来自哪条规则、哪个问题）。
- 已有同类约束的规则会跳过并提示「duplicate of K3」。判重：`near` 看 ref + pin，`orient` 看 ref，`keepout` 看 `except_nets_of`，`reserve_channel` 看区域重叠超过一半，`diff_pair` 看两条网络，`plane_fanout` 看网络。
- 可选字段 `weight`（罚分倍数，默认 1）。不认识的类型保留但忽略，格式不对的条目丢弃，都会在报告的 `constraints.warnings` 里说明。

| 类型 | 字段 | 违反条件与违反量（mil） |
|---|---|---|
| `near` | `ref`、`pin`（`"U1.48"` 或 `"Y1.*"`）、`max_mil` | 焊盘距离超过 `max_mil` 的部分。量法与分析器一致：只比较同网络的焊盘对（退耦电容的电源脚 → IC 引脚，晶振脚 → 时钟脚，负载电容 → 晶振脚），不比较 GND 对 |
| `orient` | `ref`、`allowed: [角度]` | 角度不在 `allowed` 内（容差 0.5°）。违反量是最外侧焊盘偏离最近允许角度时位置的距离 |
| `keepout` | `rect`，可选 `except_nets_of`（`"U1:W"`）、`anchor` | 可移动器件的本体压进 `rect`，量是各器件的压入深度之和。与 U1 西侧引脚有共同（非 GND）网络的器件、另一面的器件不算。带 `anchor`（提出时 U1 的位姿）时，U1 移动后禁布区跟着平移、旋转 |
| `reserve_channel` | `region`、`min_width_mil`、`nets` | 通道条带：`region` 不足 `min_width_mil` 的边先放宽，短边再收窄到 `min_width_mil`，即沿长边走向、宽 `min_width_mil` 的走廊。量是压进条带的可移动器件的压入深度之和 |
| `diff_pair`、`plane_fanout` | 同提出时 | 布线规则，不算布局违反；报告的 `constraints.routing_rules` 原样列出，留给布线设置使用 |

固定器件不算违反者（谁也挪不动它），只在 `fixed_inside` 里列出。

## 自动网络规则（rules gen）

新板子不用再手写 `net_rules`：按电源上挂的器件估电流，算线宽；按差分对类型定目标阻抗，算线宽和间隙。

```powershell
free-router rules gen --work <dir>                                  # 只出报告（中文表格），不写文件
free-router rules gen --work <dir> --apply                          # 写进 floorplan.json（先备份 .bak）
free-router rules gen --work <dir> --apply --overwrite              # 连手工值一起替换
free-router rules gen --case rc4 --floorplan runs/x/floorplan.json --apply  # 评测集的板子：写到副本里
```

报告每行一个网络：类别、估计电流和理由、建议线宽/间距、现有手工值、差别。`--json` 输出同样内容。

**下限：工厂能力和编辑器 DRC 取严**

- **工厂能力**：来自 `free_router/data/fab_jlc.json`，嘉立创公开的工艺能力和叠层，注明来源和核对日期。
- **编辑器 DRC 规则**：工作目录里有 `drc_rules.json` 时，最小线宽、线距、铜到铜间距、差分对线宽和间隙都取两者中较严的。这个文件由 MCP 的 `pcb_flow_drc_gate` 从编辑器读出，内容就是 `pcb_Drc.getCurrentRuleConfiguration()`。
  - 也可以用 `--editor-rules <file>` 指定；`--editor-rules none` 忽略。
- **为什么要取严**：编辑器的默认规则比嘉立创能力严，例如：
  - 最小线宽 5 mil，嘉立创 3.5 mil；
  - 线到焊盘 0.152 mm，嘉立创 0.1 mm；
  - 差分对间隙 6 mil，嘉立创 3.5 mil。

  只按工厂能力出规则，编辑器 DRC 会报错。
- **手工值低于下限**：`net_rules.default` 低于下限时，报告会标出来。

```powershell
free-router fab check --editor-rules work/drc_rules.json [--layers 4] [--json]   # 逐项对比：编辑器更严 / 更松 / 一致
free-router fab show [--layers 4]                                                  # 工艺能力和叠层
```

编辑器规则比工厂松的项目（DRC 会放过工厂做不了的）在 `fab check` 里标为“更松”。

**电源线宽**

1. 分类：地（GND…）、电源（名字像电源，或挂了两个以上对地电容），以及经功率二极管、磁珠、电感、保险丝、≤1 Ω 电阻和电源相连的网络（如经二极管并入 12 V 的 `IGN_12`、开关节点）。
2. 每条电源的电流 = 挂在上面的负载 + 经它供电的下游电源。
   - 器件按型号查表，取正常工作的上限，例如 STM32H7 0.4 A、CAN 收发器 75 mA、ESD 器件 0。认不出的 IC 按 50 mA。
   - 多电源器件：管脚最多的那路算全额，其他路算 20%。
   - 电阻按 V/R；线性稳压器输入电流等于输出电流；开关稳压器按功率折算（效率 0.85）。
   - 稳压器的额定电流是上限（AMS1117 1 A，K7805M-1000 1 A …）。
   - 连接器：没有稳压器供电的网络，连接器是输入；同一网络上还有别的连接器，算直通到板外，按 0.5 A，只算在本网络。有稳压器供电的网络，连接器算供到板外，按 0.5 A（调试口按 50 mA）。
   - 只接一个 IC 和电容的网络（VCAP、VDD33USB 这类内部稳压去耦脚）算 0。
3. 线宽按 IPC-2221：外层 k = 0.048，温升 10°C，铜厚取叠层（默认外层 1 oz）。有可布线的内层时也按内层算，取较宽的。
   - 再按最远焊盘的距离查压降（默认不超过电压的 3%）。
   - 下限是默认线宽，上限 40 mil（再宽应铺铜）。
   - 不能超过网络上最窄焊盘能引出的宽度：焊盘短边，且离相邻焊盘留够间距。超过时报出是哪个焊盘。
4. 有平面的网络（`pours`）：电流走平面，走线只是扇出短线，按单个贴片焊盘的最大电流算；通孔焊盘直接连平面，不算。
5. 间距：默认间距和 IPC-2221 B2（外层、无涂覆）按电压要求的间距取大。30 V 以下只要 0.1 mm，默认值总是够。

电流估计不准时，在 `floorplan.json` 里指定：

```jsonc
"rules_gen": {"currents": {"+12V_RAW": 2.0}, "offboard_a": 0.5, "temp_rise_c": 10, "max_width_mil": 40, "drop_pct": 3}
```

**差分对**

| 类型（按网络名） | 目标阻抗 | 处理 |
|---|---|---|
| USB 高速（480 Mbit/s） | 90 Ω | 算线宽和间隙 |
| USB 全速（12 Mbit/s） | — | 阻抗和长度差都不关键：默认线宽，长度差预算 10 mm |
| 以太网、LVDS / MIPI、HDMI | 100 Ω | 算线宽和间隙 |
| PCIe | 85 Ω | 算线宽和间隙 |
| CAN、RS-485 / 422 | 120 Ω | 慢速总线，阻抗不关键：默认线宽，只写长度差预算 |

- 外层边耦合微带线，参考面是相邻层，带阻焊。单线 Z0 用 Hammerstad–Jensen 公式（含铜厚修正），耦合项 A·e^(−B·s/h)·((w+dw)/h)^C；系数对嘉立创阻抗计算器校准过（4 种叠层、26 组线宽：均方根误差 2%，最大 5%；留一个叠层不参与拟合时最大 7%）。不校准的老公式均方根 18%、最大 34%，而且总是偏宽。
- 计算器的约定：外层 prepreg 一律 εr 4.3，外层 1 oz 成品铜厚 1.6 mil，阻焊在基材上 1.0 mil、线上 0.6 mil、εr 3.8，线顶比线底窄 0.5 mil。够用来选线宽；下单做阻抗控制时以板厂计算器为准。
- 只跑 USB 全速（12 Mbit/s，例如 MCU 内置 PHY）时阻抗不关键，可写 `"rules_gen": {"uncontrolled": ["usb"]}`，按默认线宽布。RC4 上 11 mil 的 USB 线让布线分变差约 9 分（见路线图「第 3 步：自动规则」），而 Freerouting 并不会把两条线并排布，宽线换不来阻抗。
- 间隙先取默认间距：算出的线宽太细就放宽间隙，比焊盘宽就收窄间隙（最小为工厂最小间距，多层板 3.5 mil）。还不行就按焊盘宽度取，并注明阻抗会偏高。
- 叠层：`floorplan.json` 的 `"stackup"`，可以写嘉立创叠层名（`"JLC04161H-3313"`），也可以写自己的数。没写时 4 层板用 JLC04161H-7628（外层到 L2 0.2104 mm，外层 1 oz，内层 0.5 oz），6 层板用嘉立创默认 6 层叠层，2 层板用 1.6 mm FR4（εr 4.6）。2 层板参考面太远，报告会提示做不了阻抗。

```jsonc
"stackup": "JLC04161H-3313"            // 或 {"dielectric_mm": 0.2104, "er": 4.3, "outer_oz": 1, "inner_oz": 0.5}
```

- 长度差预算和分析器一致：慢速总线用 `diff_skew_slow_mm`（默认 10 mm），其他用 `diff_skew_mm`（默认 1 mm）。

**写入（`--apply`）**

- `net_rules`：只给没有条目的网络加；和默认值一样的不写。已有手工值时只在报告里列出建议，加 `--overwrite` 才替换。
- `diff_pairs`：加 `impedance_ohm`；高速对加 `max_skew_mm`（全速 USB、慢速总线不加，分析时按默认 10 mm 预算）；受控阻抗的对再加 `width_mil`、`gap_mil`；不做阻抗控制的加 `impedance_controlled: false`。已有条目只补缺的字段。
- 文件的键顺序、缩进、换行符不变，先写 `.bak`。评测集（`--case`）的板子是冻结的，必须用 `--floorplan` 指定副本。
- MCP 的 `dsn_prep.py` 读这些字段：差分对两条网络用 `width_mil`（`net_rules` 里单独写的优先）；`gap_mil` 和普通间距不同时，写成 Freerouting 认识的 `(class_class (classes P N) (rule (clearance gap (type wire_wire))))`。Freerouting 2.6 不会把差分对并排布，这条规则只保证 P、N 之间不小于这个间距。
- `dsn_prep.py` 还把每对写成 `(pair <名> (nets "P" "N") (gap <gap_mil>) (max_skew <mil>))`。原版 Freerouting 跳过这一段；我们自己的 Freerouting 分支读它：有 `gap` 的对布完拉近，有 `max_skew` 的对布完绕线到这个长度差以内。

分析器怎么用约束：

1. 每条违反项变成一个 `constraint` 问题（`CN1`…），附修正建议。
2. 已采纳的规则不再出现在 `rules_proposed`，改列在 `rules_already_accepted`。
3. 移动建议如果会**新违反**某条约束，或让一条已违反的约束更糟、而且被移动的正是这条约束约束的器件（`near`/`orient` 的 ref、压进禁布区的器件），就丢掉，列在 `rejected_by_constraint`。只移动另一端不算：例如旋转 U4 让它本来就很远的退耦电容更远一点，不拒绝，因为该动的是电容。晶振和负载电容整组判断。
4. 推荐组合每加入一组移动，也按同样规则对整组复核。

### 给布局优化器的罚分

```python
from free_router import constraints as cons
idx = cons.index(board, cons.load(board))      # 每次运行建一次索引（RC4 约 36 条约束、574 项，4 ms）
cons.penalty(board, idx)                       # 总罚分，mil，全部满足时为 0（RC4 约 0.5 ms）
cons.penalty(new_board, idx, refs=["C12"])     # 只算依赖这些器件的项
```

罚分是各项违反量 × `weight` 之和，单位 mil。`near`/`orient` 每条约束一项，`keepout`/`reserve_channel` 每个（约束，可移动器件）一项。哪些项依赖哪个器件在建索引时就确定，与器件位置无关，所以增量计算是精确的：

```python
# new_board 与 board 只差 refs 的位姿（placement.with_moves / transformed）
full_new = full_old - cons.penalty(board, idx, refs) + cons.penalty(new_board, idx, refs)
# 等价写法：full_old + idx.delta(board, new_board, refs)
```

RC4 上移动一个器件的增量（新旧两次调用）约 20 µs。器件的面（Top/Bottom）、网络和固定标志在建索引时读取，之后不能变。

## 尝试历史（history）

记录试过的移动和结论，避免下一轮再推荐同一个无效移动（tabu）。

```powershell
free-router history record --history <dir>/history.json --moves moves.json --verdict worse --source diff --delta score_route=+3.1
free-router analyze --work <dir> --history <dir>/history.json --out runs/r5
```

文件格式：

```jsonc
{"version": 1, "entries": [{"moves": [{"ref", "x", "y", "rot"}], "verdict": "better|worse|tie",
                            "delta": {"score_route": 3.1}, "source": "verify|diff|manual", "time": "2026-12-08T10:00:00"}]}
```

- `--moves` 可以是移动列表，也可以直接给 `bundle`（`{"moves": [...]}`）。写文件是原子的。
- 匹配：位号相同、目标位置相差不超过 `history_tol_mil`（默认 20 mil）、角度相同（记录里没有角度则不比较）。多条记录都匹配时以最新的为准。
- 一条记录里有多个移动时，结论算到其中每一个移动上。想要更细，就逐个移动验证、逐条记录。
- 匹配到 `worse` 或 `tie` 时：
  - 按收益挑出的建议（拥塞、交叉、绕行）直接丢掉；
  - 按规则给出的建议（退耦、晶振、扇出带、差分对布局、约束修正）保留但降级：排到最后，标 `tabu`，不进推荐组合。
- 两种都列在报告的 `tabu` 里，`summary.md` 里标 `TRIED BEFORE`。

## 在 MCP 中使用（easyeda-all-in-one-mcp）

MCP 提供两个工具，会自动找到已用 `pip install -e .` 安装的 free-router，或通过环境变量 `FREE_ROUTER_HOME` 指定的目录：

- `pcb_flow_analyze { workDir, refresh?, preroute?, moves?, compareTo?, top?, whatif? }`
  - 默认先从编辑器快照 `board.json`、`tracks.json` 和 `analyze.dsn` 再分析，并尽量导出原理图器件到 `work/sch.json`（读不到时保留已有文件，结果里的 `schSnapshot` 说明原因）；`refresh: false` 复用 `work/` 下已有文件，不需要编辑器。
  - 返回 `summary.md` 内容和一段 JSON 摘要（含 `bundle`）；报告写到 `<workDir>/work/analysis/<时间戳>/`。
  - 传 `moves` 只做离线试算：不写编辑器，不带旧走线，也不会成为下一轮的对比基准。
  - `compareTo: "previous"` 附上与上一轮**真实板状态**的差异；如果一边已布线、一边未布线，只比较布局层面的指标和问题。
- `pcb_flow_apply_moves { workDir, moves }`：按位号把器件移到给定的 `{x, y, rot}`，省略 `rot` 时保持当前角度。会清空走线、过孔和铺铜（移动后原布线已失效），然后刷新 `board.json`。

典型一轮：`pcb_flow_analyze` → 看 `bundle`（或自己挑建议）→ `pcb_flow_analyze {moves}` 试算 → `pcb_flow_apply_moves` → `pcb_flow_autoroute` → `pcb_flow_analyze {compareTo: "previous"}`。

布局优化和验证（见下文「布局优化」，要几分钟，异步运行，超时后连同 Freerouting 子进程一起结束）：

- `pcb_flow_optimize { workDir, refresh?, maxMoves?, iters?, chains?, finalists?, seeds?, lock?, moveUi?, timeoutSec? }`：返回 `summary.md`、`bestMoves`（总体最好）和 `bestMovesSmall`（移动数不超过 `maxMoves` 里最好），结果写到 `<workDir>/work/optimize/<时间戳>/`。
- `pcb_flow_verify_moves { workDir, candidates: {name: moves}, refresh?, seeds?, timeoutSec? }`：把给定的移动集合和当前布局一起多种子布线比较。分析器的推荐方案在应用前宜先这样验证（第 2a、2b 步实测它在 RC4 上会让布线变差）。

DRC 门槛：`pcb_flow_drc_gate { workDir, baseline?, rebuild?, rules? }` 先重建铺铜再跑编辑器 DRC，和基线比出通过 / 不通过。

- **先存基线**：布线前对原板跑一次 `baseline: "save"`，原有的错误（例如复制工程带来的网表不一致）就不会算进去。
- **之后默认 `compare`**：没有哪一类错误比基线多就算通过。
- **同时检查规则**：把编辑器的 DRC 规则存到 `work/drc_rules.json`，并做一次 `fab check`。

注意：`pcb_flow_stitch` 加完缝合过孔后会自动重建铺铜；如果是手工加过孔，记得再调一次 `pcb_flow_rebuild_pours`，否则 DRC 会报铺铜与过孔的间距错误。

## 阈值

默认值见 `free_router/analyze.py` 中的 `DEFAULTS`。可以用 `--config cfg.json` 覆盖，也可以在 `floorplan.json` 里加 `"analysis": {...}`。常用项：

- `decap_max`：mil，默认 120
- `xtal_max`：mil，默认 250
- `rudy_thr` / `routed_thr`：拥塞热点阈值，默认都是 0.6
- `plane_factor`：平面层的走线容量，相对一个空闲层，默认 0.35
- `diff_skew_mm`：差分对长度差阈值，默认 1.0；`diff_skew_slow_mm`：CAN / LIN / RS-485 对，默认 10
- `decap_owner`：`{"C30": "U3"}` 或 `{"C30": "U3.5"}`，手工指定退耦电容属于哪个 IC（或哪个脚），优先于原理图
- `decap_ignore`：`["C26"]`，不是退耦用途的电容（滤波、别处的储能）
- `bundle_max`：推荐组合最多几条移动，默认 8
- `history_tol_mil`：建议与历史记录里的移动按多远算同一个，默认 20（mil）
- `engine`：`global`（默认）或 `proxy`
- `gr_util_thr`：全局布线利用率热点阈值，默认 0.9
- `gr_via_cost` / `gr_wrong_way`：过孔代价（以格长计，默认 4）和逆首选方向走线的代价倍数（默认 2.5）
- `gr_verify_top`：每个器件做全局布线复核的候选数，默认 2
- `plane_trace_min_mm`：平面网络在非平面层上的走线超过多少毫米才报 `plane_net_traces`，默认 30

## 全局布线器（P2）

`free_router/groute.py`，也可以单独调用：

```python
from free_router.io_easyeda import load_workdir
from free_router.groute import GlobalRouter
gr = GlobalRouter(load_workdir(work_dir))   # 只用布局：焊盘、网络、平面；已有走线不参与
print(gr.run())            # wire_mm, vias_signal, vias_plane, overflow, overflow_fanout, failed_nets, ...
gr.net_report()            # 每个网络：wire_mm, ideal_mm, detour, vias, overflow_edges
gr.evaluate_moves(board_after, ["U4"])   # 增量重布，返回 gr_* 收益
```

- 网格：默认 50 mil 的 gcell × 全部铜层。边容量为格宽除以线距，焊盘占用的部分按 0.85 折减，平面层再乘 `plane_factor`。每个格子有过孔容量。平面网络的每个贴片焊盘预先占一个扇出过孔。
- 布线：每个网络按 Prim 顺序用多源 A* 连成树，然后 PathFinder 协商拥塞：代价 =（基础 + 历史）×（1 + 当前惩罚 × 超限量），超限网络拆掉重布，直到无溢出或达到 `gr_iters` 轮。
- 层方向：奇偶层交替首选水平、垂直方向，逆向走线乘 `gr_wrong_way`。没有这一项的话，全局布线里交叉不付代价，过孔会被严重低估。
- 溢出分两类：`overflow` 是布线器本可以协商掉但没能解决的；`overflow_fanout` 是平面扇出过孔挤在同一格里放不下，属于焊盘密度或布局问题，不计入前者。
- 它是估计：不做设计规则级的详细布线，线长按格子曼哈顿距离计。
- 校准结果（[roadmap 第 2a 步](docs/roadmap.md)）：
  - 线长排序可靠，和实际总线长的 Spearman 相关 0.85–0.95；
  - 信号过孔数不可靠：RC4 估 37 个，实际约 94 个，排序也对不上，调参修不好。
- 所以布前比较布局时用 `metrics.route_cost`：0.05 × 全局线长 + 0.3 × 飞线交叉 + 溢出项。它和实际布线分的 Spearman 相关是 0.79–0.83，噪声上限约 0.92。
  - 它只适合粗筛：两个布局实际分差小于 5 分时，排对的概率只有六成多。

## 性能与原生内核

A* 搜索有一个可选的 C 实现（`free_router/native/frcore.c`，通过 ctypes 加载）。不编译也能用，只是慢一些；两种实现的路由结果完全相同（有测试保证）。

```bash
python -m free_router.native.build     # Windows 用 vswhere 找 MSVC（Build Tools 即可），其他平台用 cc/gcc/clang
FREE_ROUTER_NATIVE=0 free-router ...   # 临时禁用原生内核，走纯 Python
```

编译产物 `free_router/native/_frcore.{dll,so,dylib}` 不入库。报告的 `meta.engine` 和 `GlobalRouter.run()` 的 `native` 字段会说明用的是哪种实现。

加速来自三处：

- **增量代理模型**（`whatif.ProxyModel`）：缓存每个网络和每个器件对 RUDY、容量、MST、飞线交叉的贡献，试算一次移动只重算被移动器件和受影响的网络。结果与整板重算逐项相等，单次从 12.9 ms 降到 0.6 ms。
- **向量化合法位置搜索**（`placement.find_legal_near`）：所有候选位置和旋转一次性与其他器件的外框做 numpy 比较，只构造最终选中的那个。
- **全局布线器**：状态改为 numpy 数组，A* 下沉到 C；what-if 只换掉被移动器件的容量贡献、只拆重布受影响网络，不再重建整个布线器。

实测（Windows，单线程）：

| 场景 | 优化前 | 现在（原生） | 纯 Python |
|---|---|---|---|
| RC4 完整预布线分析（含进程启动；括号内为 `meta.timing_s.total`） | 15.2 s | 0.6 s（0.35 s） | 0.95 s（0.71 s） |
| RC4 整板全局布线 | 0.243 s | 0.048 s | — |
| RC4 单次增量 what-if | 32 ms | 1.9 ms | 7.9 ms |
| 合成板 16 IC / 150 网络：整板 / what-if | 0.83 s / 49 ms | 0.11 s / 4.8 ms | — |
| 合成板 49 IC / 500 网络：整板 / what-if | 20.0 s / 587 ms | 1.65 s / 34 ms | — |
| 合成板 100 IC / 1100 网络：整板 / what-if | — | 7.7 s / 40 ms | 89 s |

原生与纯 Python 的报告除 `native` 标记和耗时外逐字相同。500 网络的板子上约 75% 的时间在 C 的 A* 里（约 3500 次搜索，每次 0.3 ms）。再往下需要换算法，见「已知局限」。

## 布线评测（bench）

用一组固定的板子衡量「布线效果」，用来判断改动是变好还是变差。整体路线见 [docs/roadmap.md](docs/roadmap.md)。每块板的流程：

1. 用 MCP 的 `dsn_prep.py` 从 `route_raw.dsn` 生成 DSN，写入网络规则和平面。
2. 用 Freerouting 2.6 原生 CLI 布线。默认不开优化器，结果是确定的。
3. 直接读 SES 做布后分析并打分。

门槛同时检查连通、工厂最小线宽和布线器违规证据。输入已有违规时，使用绑定 DSN / SES SHA-256 的完整违规集合计算新增项，不用总数相减；缺失、损坏或与文件不匹配的证据会使门槛失败。兼容旧引擎时，仅接受原始输入、输出违规数均为零。详见 [布线证据契约](docs/routing-evidence.md)。

只提供 SES、没有布线器日志时，`score` 仍输出独立的 `connectivity_gate`，但不会把连通结果当作完整 DRC 通过。当前验证使用 `--jobs 1`，每个 Freerouting 进程的 autorouter / optimizer 默认线程数也为 1。

全程不需要编辑器。

```powershell
copy bench\cases.example.json bench\cases.local.json   # 填入自己的板子（pcb_work 目录）和 dsn_prep.py 路径
free-router bench freeze                                # 把各板输入冻结到 bench/fixtures/<name>/
free-router bench run --jobs 3 --out runs/bench-a       # 布线并打分，写 results.json 和 summary.md
free-router bench run --set scoring.via_costs=200 --baseline runs/bench-a --out runs/bench-b
free-router bench compare runs/bench-a runs/bench-b
# 参数扫描：每组参数 × 每块板都布一次，按综合分排序；带上种子可以看到同一组参数的波动
free-router bench sweep --jobs 12 --grid scoring.default_undesired_direction_trace_cost=1.0,1.25,1.5 \
  --grid scoring.via_costs=50,75 --grid autorouter.item_order_seed=1,2,3,4 --out runs/sweep-x
# 校准：每块板生成一批布局变体，比较布前估计和 Freerouting 实际结果的排序（结果写 calib.md）
free-router bench calib --only rc4 h723 --seeds 4 --jobs 10 --out runs/calib-a
free-router bench calib --rescore runs/calib-a --reestimate   # 改了评分或估计后重算，不重新布线
# 拥塞变体：把不固定的元件按比例往中心收拢（0.9–0.4），看估计能否提前发现布不通
free-router bench calib --plan squeeze --only rc4 h723 --seeds 4 --jobs 8 --out runs/calib-squeeze
# 给单个 SES 打分（与 bench 同一套指标和权重），MCP 多次试布时用它挑最好的一次
free-router score --work <pcb_work> --ses work/route_s2.ses --router-log work/route_s2.log --json
```

- `sweep --mode axes` 每次只改一个参数（其余取各自的第一个值），适合先看哪些参数有用。
- 扫描结果在 `sweep.md`：
  - 网格里有 `autorouter.item_order_seed` 时，会按其余参数汇总各种子的均值、最好值和门槛通过数；
  - 「布线分」是综合分去掉差分对一项，差分对受布线顺序影响很大，单独看。

- `bench/cases.local.json` 和 `bench/fixtures/` 都含板子数据，已被 `.gitignore` 忽略。
- Freerouting 从 `FREEROUTING_CLI` 或 MCP 的安装目录（`pcb_flow_router_setup`）查找。
  - `FREEROUTING_CLI` 也可以指向一个 `.jar`（例如自己编译的 Freerouting 分支），这时用 `java -jar` 运行。
  - Java 取 `FREEROUTING_JAVA`（java 可执行文件或 JDK 目录），没有就用 PATH 上的 `java`。Freerouting 2.6 要 Java 25。
  - `FREEROUTING_JAVA_OPTS` 里的 JVM 参数（空格分隔，如 `-Xmx4g`）放在 `-jar` 前面。
  - 自己的分支也可以编成原生 exe（分支仓库的 `scripts/build/free-router-native-windows.cmd`），直接让 `FREEROUTING_CLI` 指向它。
- Freerouting 用 bench 自己的用户数据目录：`FREEROUTING__USER_DATA_PATH`，默认是系统临时目录下的 `free-router-freerouting`，不读写 `%APPDATA%\freerouting\freerouting.json`。
  - 原因：版本号不同的 Freerouting 启动时会重写那个文件并清空 router 段，之后本机所有 Freerouting 的结果都会变。
  - bench 固定传 `automatic_neckdown=false`、`fanout.enabled=false`、`max_threads=1`（后两项原来只写在用户文件里）。
- 每块板都有硬超时，超时后连同子进程一起结束。
- `--set KEY=VALUE` 原样传给 Freerouting，作为 `--router.KEY=VALUE`。可调的项见 `%APPDATA%\freerouting\freerouting.json` 的 `router` 部分，例如：
  - `scoring.via_costs`、`scoring.plane_via_costs`、`scoring.start_ripup_costs`；
  - `scoring.default_preferred_direction_trace_cost`、`scoring.default_undesired_direction_trace_cost`。
- `--planes` 临时覆盖各板的 `dsn_planes`，`--optimize` 打开优化器（很慢）。
- 所有布线都关掉 Freerouting 的 `automatic_neckdown`（可用 `--set automatic_neckdown=true` 打开）。它会把小引脚附近的线收窄到 3 mil，低于工厂最小线宽，导入编辑器后还会引起 DRC 间距错误。

### 关键网络先布（--critical-first）

```powershell
free-router bench run --critical-first --baseline runs/bench-a --out runs/bench-c
free-router bench sweep --critical-first --grid autorouter.item_order_seed=1,2,3,4 --out runs/sweep-c
```

Freerouting 能认出差分对，但不按差分对布线。这个选项用 Freerouting 自己分两步布，不另写布线器：

1. **第 1 步：只布关键网络。**
   - 关键网络：两端各一个焊盘的差分对，加上 floorplan 的 `critical_nets`。
   - 焊盘离关键焊盘 150 mil 以内的网络也一起布（平面网络只带这些焊盘）。不带它们时，最短的关键走线会把旁边引脚的出线堵死。
   - 其余网络从 DSN 的 `(network)` 里删掉。焊盘还在，仍然是障碍。
   - 试 9 种布法：布线顺序种子、先布 P 再布 N（或反过来）、过孔代价 200、方向代价 2.5、只用一个信号层。
   - 按差分对指标挑最好的一次：长度差超出预算、P/N 过孔差、耦合比例，再加上过孔数和线长。只留关键网络的走线。
2. **第 2 步：锁定后布其余网络。**
   - 选中的走线和过孔以 `(type protect)` 写进完整 DSN 的 `(wiring)`。Freerouting 不会拆、也不会删它们。
   - 其余网络照常布，参数和不加选项时一样。

- 布完检查锁定的铜皮是否原样保留，结果在 `results.json` 每块板的 `critical.intact`。
- 第 2 步留下未布通或新增违规时，自动去掉锁定重布一次（`critical.fallback`），门槛不会因此变差。
- `--critical-first all`：多点总线（CAN 等）也算关键网络。实测锁这么多线会堵住别的网络，大多回退成普通布线，不推荐。
- `summary.md` 多一节「关键网络先布」：选中的布法、锁定了多少走线和过孔、是否原样保留。
- 每块板的第 1 步最多同时跑 2 个 Freerouting。每次布线比不加选项多 20–40 s。
- 函数是 `free_router/critical.py` 的 `route_critical_first()`，优化器的精评和 MCP 以后可以直接调用。
- 效果见 [roadmap 第 3 步](docs/roadmap.md#第-3-步先布关键网络2026-12-08)：差分对一项变好，布线分略差，合计在噪声附近。默认不开。

指标：

- **门槛**：未布通为 0，没有新增间距违规，也没有比工厂最小线宽更细的线（floorplan `min_width`；没写时取工厂参数文件 `free_router/data/fab_jlc.json`：多层板 3.5 mil，1–2 层板 4 mil）。未布通取布线器报告和 free-router 连通性分析中较大的一个。
- **主要指标**：
  - 信号过孔数、平面扇出过孔数、总线长；
  - 平面网络走线长度：电源/地在信号层上的长线，不算扇出短线；
  - 平面层上的信号线长度；
  - 绕行比 p90；
  - 差分对：长度差、P/N 过孔数、耦合比例。耦合比例只对高速差分对计分（见下面「差分对速率」）。
- **综合分**：越低越好，权重在 `bench.WEIGHTS`。综合分只用来排序，比较时看逐项变化；`summary.md` 里变差的项加粗。
- **信号完整性**：`results.json` 每块板的 `metrics.si`，`summary.md` 里单独一张表（见下节）。只报告，不计入综合分。

## 信号完整性检查

`free_router/si.py`。布线之后检查回流路径相关的问题。每条问题带位置（mil）、网络、长度和一句中文说明。

```powershell
free-router si --work <pcb_work>                              # 用 work/tracks.json（编辑器里的布线）
free-router si --work <pcb_work> --ses work/route_s2.ses      # 检查一次自动布线结果
free-router si --case rc4 --ses runs/bench-a/rc4/route.ses --out runs/si-rc4   # 评测集的板子；写 si.json、si.md
free-router si --work <pcb_work> --json                       # 给 MCP 用的 JSON
```

`analyze` 在有布线时也会跑这些检查，问题类型是 `si_*`，指标在 `metrics.si`。`--config` 里写 `"si": false` 可以关掉。

**差分对速率**：分析器、`rules gen`、bench 打分和 `si` 用同一个判断（`semantic.pair_speed`）：

- floorplan `diff_pairs` 里写了 `"speed": "hs" | "fs" | "slow"` 的，以它为准；
- 名字是 CAN / LIN / RS-485 的，算慢速总线；
- USB 对默认算全速。只有对上（直接或经过串联电阻）接着高速器件时才算高速：ULPI PHY（USB3300 等）、高速 hub 或转换芯片（FE1.1s、GL850、FT232H 等）、带高速 PHY 的 MCU（STM32F723、i.MX RT 等）；
- 其他（以太网、LVDS 等）算高速。

全速 USB 的比特时间约 83 ns，十几毫米的长度差（约 0.1 ns）没有影响，所以和慢速总线一样：长度差预算 10 mm，耦合不计分，不做阻抗控制。

**关键网络**：差分对、时钟（名字含 CLK、SCK、XTAL、OSC、HSE、MCO 等，或接晶振的网络）、高速网络（USB 数据线、ETH、SDIO、QSPI 等）。CAN / LIN / RS-485 和 USB 全速算慢速差分，权重减半。GND、电源和平面网络不检查。`si_critical` / `si_ignore` 可以按名字（正则）增减。

检查项：

| kind | id | 检查什么 |
|---|---|---|
| `si_reference` | SR | 每段走线的参考层是叠层里离它最近的**另一个**有铺铜的层（4 层板：Top→Inner1，Bottom→Inner2）。沿走线中心每 2.5 mil 取一点，看参考层这里有没有铜。分三种：跨平面分割（一边是 A 网络的铺铜，另一边是 B 网络）、横跨缝隙（两边都有铜，走线下面没有，例如平面被其他走线切开、反焊盘连成一片）、超出铺铜范围 |
| `si_return_path` | RP | 关键网络的过孔两侧参考不同的平面时，回流要跟着换平面。两个平面是同一网络（都是 GND）时，100 mil 内要有该网络的过孔；网络不同（GND 和 +3V3）时，150 mil 内要有跨这两个网络的电容 |
| `si_stub` | SB | 关键网络上，从主路径（驱动到接收）分出去的支线超过 3 mm：通向第三个焊盘（保护二极管、负载电容、USB-C 的 A/B 脚），或末端悬空。慢速差分放宽到 25 mm |
| `si_via_stub` | VS | 通孔只用到一部分层，剩下的孔壁是残桩。通孔板上很常见，严重度很低 |
| `si_diffpair` | SD | 差分对的补充检查：P/N 走在不同层的长度、一条腿换层而另一条腿附近没有过孔、离开焊盘 100 mil 以后仍分开走的长度。长度差、耦合率、过孔数在 `diffpair` 里，不重复报 |

铺铜怎么算：

- 来自 `floorplan.json` 的 `pours`：矩形（`x0/x1/y0/y1`）或多边形（`points`）。有平面但没给形状时按整块板算。
- 同一层有几个网络的铺铜时，`priority` 大的优先；没写时小块的优先（大平面里挖出的一块别的网络）。不同网络之间留出间距。
- 其他网络的过孔和通孔在每个平面层上挖出反焊盘；平面层上的其他网络走线和焊盘也挖掉（共用平面层、2 层板的底层 GND）。挖空的间距默认用板子的线距规则，`si_plane_clear_mil` 可改。
- 走线自己网络的过孔周围的反焊盘不算缺陷。
- 2 层板：顶层走线参考底层铺铜；底层走线只有本层铺铜，算共面参考，不计入无参考长度。整板没有铺铜时只给一条提示，不逐线报。
- 栅格 2.5 mil。

阈值（`analysis` 或 `--config`，见 `si.SI_DEFAULTS`）：

- `si_return_via_mil` 100、`si_return_cap_mil` 150：常用的经验值是回流过孔离信号过孔 50–100 mil。电容放宽一些，因为它通常是退耦电容兼任。
- `si_stub_mm` 3、`si_stub_slow_mm` 25：上升时间 0.5 ns 时，残桩在 5–7 mm 以上才明显；3 mm 偏严，严重度按长度增长。
- `si_min_gap_mil` 8：比这短的无铜段当作栅格误差。一条走线切开平面，留下约 18 mil 的缝。
- `si_noref_min_mm` 0.5：普通网络的无参考长度小于这个值不报。关键网络只要跨分割或跨缝隙就报。
- `si_breakout_mil` 100、`si_diff_layer_mm` 1。

关键网络参考的是电源平面而不是 GND 时，报告里会列出长度（`si_powerref_crit_mm`）。这本身不算问题，但高速网络最好贴着 GND 走。

为什么不进综合分：阈值还没有用实测校准过；跨缝隙和平面层上的信号线（`plane_layer_signal_mm`，已在综合分里）有重复；加进去会让以前的评测结果没法直接比较。所以 bench 只在 `summary.md` 里列一张表，比基线变差的项加粗。

局限：

- 只看走线中心线下面有没有铜，不算回流绕行的实际长度。
- 平面被切成互不相连的几块时，同一网络的两块之间也算「缝隙」，不判断是不是孤岛。不检查热焊盘和铺铜细颈。
- 盲孔、埋孔按通孔算。
- 关键网络只按名字和器件判断，不知道真实速率。USB 全速、CAN 这类慢信号也会报换层缺回流，严重度已降低。

## 布局优化（optimize / verify）

自动搜索更好的布局，并用 Freerouting 实际布线验证。全程不需要编辑器，也不改板子，只输出移动清单。

```powershell
free-router optimize --case rc4 --out runs/opt-rc4                     # 评测集里冻结的板子
free-router optimize --work <pcb_work> --dsn-prep <dsn_prep.py> --out runs/opt-x   # 工作目录里的当前板子
free-router verify --case rc4 --moves a.json b.json --out runs/verify-x            # 只验证给定的移动集合
```

分三步：

| 步骤 | 做什么 | 每个候选耗时 |
|---|---|---|
| 1. 搜索 | 模拟退火，代价是快速代理指标：0.05 × 最小生成树线长（mm）+ 0.3 × 飞线交叉数。8 条链并行，一半不限移动数，一半最多移动 `--max-moves`（默认 8）个器件 | 毫秒级 / 步 |
| 2. 粗筛 | 对每个候选算全局布线估计 `route_cost`；估计比原布局至少好 `--min-gain`（默认 3）分的，每组取前 `--finalists`（默认 2）个 | 约 1 s |
| 3. 精评 | 原布局、入围候选和分析器自己的推荐方案，各用 `--seeds`（默认 4）个布线顺序跑 Freerouting，比较布线分均值 | 约 1 min / 次布线 |

- 快速代理在第 2a 步的数据上排序能力和完整估计相当（RC4 / H723 的 Spearman 0.78 / 0.83，完整估计 0.79 / 0.83），而单次评估只要约 0.4 ms。
- **判定**：候选的布线分均值要比原布局低超过 `--tie`（默认 5，约等于布线顺序带来的波动）才算「更好」；门槛通过率不能下降，布线前的焊盘间距冲突不能增加；如果布线更好但差分对那部分变差超过阈值，也否决。
- **输出**：`summary.md`、`optimize.json`；有胜者时写 `best_moves.json`（总体最好）和 `best_moves_small.json`（移动数不超过上限里最好）。格式是 `[{ref, x, y, rot}]`，可直接交给 MCP 的 `pcb_flow_apply_moves`。
- **不会动的器件**：floorplan 里的固定器件；连接器；按键、LED、安装孔、测试点这类位置由外壳或用户决定的器件（`--move-ui` / `--move-connectors` 放开）；`--lock` 和 floorplan 的 `"optimize": {"lock": [...], "free": [...]}` 可以增减。
- **电气保护（守护距离）**：下面这些距离不许比现在更远，也不许超过规则上限（取两者中较大的）。
  - 去耦电容到它所属的 IC 电源脚；
  - 晶振到时钟脚、负载电容到晶振；
  - TVS / ESD 二极管到它保护的连接器脚；
  - 电感到它连接的 IC 脚；
  - 差分对两条腿上的串联元件之间。
- 器件间距按 floorplan 的 `clearance`（与 MCP 的布局器一致）。
- **拥塞保护**：`route_cost` 看不出拥塞，所以候选的全局布线首轮溢出比原布局高出 max(5, 25% × 原布局) 以上时，标为拥塞风险，不进精评。
- **已接受的约束**（floorplan 的 `constraints`，见「约束」）：
  - 搜索时任何一项都不许变差；违反的量按每 mil 0.01 分计入代价。
  - 有违反 `near` 规则的器件时，多一种移动：把它直接放到目标引脚旁（去耦电容多接在电源 / 地平面上，「朝相连器件拉近」对它不起作用）。
  - 粗筛按「估计 + 0.01 × 违反量」排序；精评时，布线分在噪声以内、但违反量减少至少 100 mil 的候选也算更好，胜者按「布线分变化 + 0.01 × 违反量变化」排。违反量增加的候选直接否决。
- `--history PATH`：把移动数不超过 8 的候选的精评结论（更好 / 更差 / 持平，否决按更差）追加到尝试历史，`analyze --history` 下一轮会据此降级或丢弃重复的建议。大范围重排不记录：它的结论说明不了其中任何一个移动。

在 RC4 / H723 上的结果见 [docs/roadmap.md](docs/roadmap.md) 的「第 2b 步结果」。

## 已知局限

- 布局优化只看「好不好布线」和上面列出的几类电气距离。散热、电磁兼容、装配方向、功能分区、丝印这些它不知道。大范围重排（几十个器件）要先人工或 agent 审一遍，再导入编辑器跑 DRC。
- 布前估计（`route_cost`）只校准过两块同家族的 4 层板，而且**预测不了拥塞**：器件挤在一起时它反而变好（见路线图「第 2a 步补充：拥塞」）。拥塞要看全局布线首轮溢出或 RUDY 溢出，且只能和同一块板的原布局相对比较。
- 全局布线是格子级估计，不保证详细布线可通；狭窄区域以 `congestion`（`source: global`）的形式提示，阈值默认是利用率 0.9。
- 上千网络的大板整板全局布线需要数秒（见上表）。进一步提速要换算法：先做 FastRoute 式的模式布线（L/Z 形），只在拥塞区域做迷宫搜索；整网布线和协商循环也下沉到 C；多网络并行。这些会改变结果，留作后续。
- 电源和地平面网络不参与全局布线和交叉计算，所以退耦移动的收益主要看移动前后的距离。
- 没有原理图快照时，退耦电容的归属只能按 PCB 距离猜；共用 `+3V3` 这类电源轨的板子请提供 `work/sch.json` 或 `decap_owner`。
- `free-router diff` 比较不同版本的报告时，只有一边才有的检查项列在 `new_checks`，不计入总严重度；两边引擎不同时，基于估计的拥塞和绕行不参与比较。
- 平面连接按「过孔或通孔落在该网络平面层上即视为连通」近似，不检查铺铜孤岛和热焊盘。
- 多点网络（如 CAN 总线）的差分长度差按整棵树计算，严重度已降权。
- 只读 EasyEDA Pro 的 pcb-flow 文件格式；KiCad 读取器留到后续。
