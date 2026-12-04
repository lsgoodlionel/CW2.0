# 小企业财务记账系统

## 2026-12-04 未覆盖功能接续（v33）

本节接续已部署且用户确认浏览器验收的6fa4535；较早章节保留当时状态。本轮新增三个统一底稿类型，备份升级为v33，应用版本仍为2.0.0。实际发布SHA、CI及部署结果按GitHub Release和既有项目进度核对。

- [x] 高级计量：PAA责任期收入、获取现金流、融资及已发生赔款现值；VFA基础项目份额、CSM与亏损桥接；POCI信用调整实际利率初始校准及后续有利/不利变动；普通第三阶段多路径净回收。默认四个独立手算例与空白业务分开，金额/概率/日期/来源缺失集中提示。PAA一年折现豁免从赔款发生日判断，POCI负累计准备与普通阶段三严格区分。
- [x] 保险监管明细：官方59张公司明细、3张集团表，1263行、7336格及137个可核公式；保留原文SHA和坐标，不改写有歧义的集团原式。27项有适用条件的风险因子、季度/年度压力情景和线性反向阈值；风险汇总可明确关联同账套、同期、同范围、确切修订的保险主表子项，来源改变自动要求重新核验。
- [x] 银行公开监管披露：核真附件22/23的KM1、CC1、OV1及第三档表3/4，共270个源行、8种版本；分档依据调整后表内外暴露和境外业务双门槛、基准与连续季度证据，按分档取完整模板，保留披露频率及过渡说明。第三档核心一级资本/总资本底线7.5%/8.5%，杠杆核验按净核心一级资本；不冒用其他档指标。
- [x] 复杂合并：受控子公司互持矩阵、同控子集团穿透、同日交易明确日内顺序、一揽子处置与失控OCI重分类。两期四表增加四个独立手算例，合计10例；综合收益OCI与所有者资本交易分别核对，控制与经济归属分开判断。
- [x] 中文表单按测算分支只展示所需字段；长明细可分页检索，过滤后编辑仍保存原行，修改金额或来源自动清除旧确认。原表列按物理列显示，悬停显示原始坐标及列义，LT01不再展开成每格一列。可下载安全XLSX模板、白名单导入1—5张同范围表，再集中核实日期、范围及实填值；空白格、公式、被动外链缓存均不自动确认。
- [x] v33备份给底稿增加稳定导出引用，恢复时两阶段映射同账套的主表关联；禁止跨账套、错类型、重复或缺失引用，失败不清空原数据。历史修订/事件保留原快照，恢复后重新核验，不能沿用旧签收。兼容没有新关联的v32备份；旧程序不支持新增类型，回退须保留旧备份。
- [x] 独立复核纠正银行分档、PAA一年豁免及一揽子处置OCI三项问题；真实PG/HTTP/Chrome验证登录、保存修订、刷新、Excel、PAA120/105、监管100、安全导入及银行分档模板。最终后端及脚本902通过、3默认跳过；显式PostgreSQL专项5通过，全部旧模块脚本通过。前端构建、四条独立Chrome回归、完整真实HTTP Chrome、契约及版本检查通过。
- [ ] 推送后按完整SHA核对CI、双镜像及Release；服务器由运维窗口按最新数据备份/隔离恢复后升级。本地验证不表示新版本已在线。
- [ ] 明确剩余边界：银行G01/G4和全部第三支柱定性/专表、全量C-ROSS底层寿险/巨灾模型、连续竞争风险与完整参与分红精算、反向持有母公司库存股、跨年一揽子处置及特殊优先权等仍需专项资料与扩展。原始公开表中的歧义、实际参数与企业事实仍需确认。selected details_ready不等于whole_report_ready或filing_ready，系统不代主管签收或报送。

依据随模板返回条文及来源：[CAS25保险合同](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm)、[CAS22金融工具确认和计量](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170908_2694655.htm)、[银行资本披露附件22](https://www.nfra.gov.cn/chinese/docfile/2023/d9637a1c485d4318986eb18929c00b63.docx)、[附件23](https://www.nfra.gov.cn/chinese/docfile/2024/4d70c90f139047d6bbec70111f6a3d0b.docx)、[保险规则及原表](https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1027902)。学习例是合成数据，不能作为实际企业签收。


## 2026-12-04 精算估值、监管主表与同控分段扩展

本节接续已发布8bc6b00后的开发；此前历史章节按当时状态保留。统一底稿仍使用v32备份结构，新增类型随新版本恢复；旧程序不能读取新增类型，回退前须保留旧备份。最终发布SHA及CI结论见GitHub Release和既有Obsidian进度，不能从代码存在推断已部署。

- [x] 精算估值五类默认工作底稿：保险GMM初始确认、CSM及亏损滚动、ECL、DCF、封闭同质生命队列年度现金流投影。按已核实参数计算，不生成生命表、退保率、PD/LGD、市场曲线；缺参可保存，不代填零或猜假设。队列核验死亡/退保互斥概率、人数守恒、年初保费费用和年末给付；同一投影可显式另存GMM候选，风险调整和合同分组仍须补齐。
- [x] 风险调整可采用已核实金额或离散非金融损失现值分布的置信水平法；ECL区分无条件边际PD与累计PD、阶段一违约窗口与损失结算期；DCF按对应期限即期曲线，防重复终值。币种、元/万元、计量日、参数来源日期及企业准则适用性有核验。小企业GMM/ECL仅作学习测算，不自动转换执行准则。
- [x] 证券公司官方附件6的52行指标表，按2024年第13号公告及2025生效版本保留行次；核对经营许可组合最低净资本、客户资产负债剔除、资本/负债、流动性与集中度全量清单。银行资本底线、储备及个别附加、杠杆和资本分层桥接；保险充足率、认可资本与评级交叉核验。监管目录可查阅，非金融账套实际应用仍阻断。
- [x] 官方保险公司64张、集团3张业务表目录，核真来源Excel及SHA；接入公司S01—S05五主表161行。未知叶子自动预置为空，公式/账内项自动计算且拒绝手工覆盖；核验跨表及账簿、有符号扣减、资本限额、三类风险相关矩阵、2023规模优惠和未来盈余上限。规模边界仅允许有依据的相邻系数，不把最低资本整体打折；季度评级及比较期必须衔接。
- [x] 同控合并追溯核对比较期期初、比较期末、本期末的原数/重述/差额、最终控制方账面试算和控制起点，并接两期四表现金权益桥接。保控交易按实际期间利润/OCI及各段持股图计算归属，不按天数平摊、不用期末比例覆盖全年；交易日净资产、资本/留存及少数权益有勾稽，保控交易不确认处置损益。
- [x] 工作台新增中文参数表单、空白业务底稿和分开的合成手算示例，保存/修订/重开/导出及本人主管复核沿用统一流程。有未保存修改时禁止处理旧快照。复杂合并可在原底稿补充同控及分段证据，历史输入/结果继续归档。所有自动就绪标记均不等于正式报送批准。
- [x] 后端及脚本最终732通过、3默认跳过；显式PostgreSQL专项5通过。真实PG+Uvicorn HTTP验证估值保存/Excel/合成签收拒绝与备份恢复。真实schema独立Chrome验证精确金额及缺参保存；完整浏览器流程按下述单独状态管理。
- [x] 完整应用Chrome：用户授权新窗口接续后，真实登录→未完底稿→未保存保护→修订→刷新重开→Excel→DCF200→合成签收409→同控四表全流程通过，真实HTTP及临时PostgreSQL，无API模拟。仅修Select可见外框点击和重复提示定位，业务代码未因测试改写；旧失败日志保留。
- [ ] 测试站当前已知8bc6b00；本次新功能待最终CI、镜像发布及运维升级后进行线上验证。真实会计主管签收由本人完成，开发和运维均不代签。
- [ ] 覆盖边界：银行G01/G4完整表式未核真；保险另外59张公司明细和3张集团表仅目录，不是全量C-ROSS计算。底层风险因子/压力测试、VFA/PAA完整计量、POCI及复杂阶段三回收、连续竞争风险与参与分红精算仍未覆盖。同控含待穿透子集团、同日多层交易的日内顺序、循环持股及一揽子处置无完整桥接时继续例外，不能标为全部金融报送功能终验。

公开依据：[CAS25](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm)、[CAS22](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170908_2694655.htm)、[CAS33修订通知](https://www.mof.gov.cn/gkml/caizhengwengao/wg2014/wg201405/201412/t20141217_1168564.htm)、[证券监管指标附件](https://www.csrc.gov.cn/csrc/c101954/c7507765/content.shtml)、[保险规则及官方样表目录](https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1027902)、[2023保险优化通知](https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1126915)。模板返回具体条文、公式、来源和适用范围。


## 2026-12-04 附注、金融量化表与复杂合并底稿（v32）

本节为当前阶段状态，较早章节的“尚未完成”按当时范围保留。源码版本仍为2.0.0，备份格式升级为v32；实际发布提交及CI以GitHub Release和既有项目进度记录为准。

- [x] 60项版本化附注模板，按企业准则、行业、已过账业务、控制范围与适用年度匹配。账内及明细余额、发生额、凭证来源自动带入；可从账内明细预填调节表，精确十进制金额不经浮点舍入，预填不代替事实确认。补充事项允许另填，不把目录等同于所有特殊交易的穷尽披露。
- [x] 银行、证券、保险两期四表，现金与权益连续性、OCI/EPS、五类风险证据；保险按组合核对GMM的CSM/亏损、PAA适用条件、分出再保与原组合上限，贷款三阶段损失准备与账簿核对。金额未知保留空值，允许保存未完底稿；缺证据或勾稽不符不进入就绪状态。
- [x] 多层控制图按实际控制判断、逐层投资权益替换与少数权益；外币期末/历史/损益汇率及折算差额；有实际调整后试算、购买价分摊与税效、现金及期间桥接时支持非同控收购、分步取得控制和失控处置的两期四表。四个可下载的默认案例明确标记为合成示例，禁止将其直接提交为本企业业务签收。
- [x] 财务报表工作台默认进入“底稿与默认模板”。新建附注自动匹配，金融专表按行业提供空白证据表；复杂合并通过有来源的结构化资料导入。保存、重开、每次修订的输入/计算结果归档和Excel下载均可追溯；附注须显式选择某份底稿关联核验包，不自动取最近记录。
- [x] 编制人提交后，由企业信息关联的在职会计主管使用本人账号确认，管理员不能代签；同一人员不能自制自审。账务、规则、企业口径或主管变更会使旧核验失效。修订保留旧输入、金额和签收事件，旧版导出标为历史快照。
- [x] v32备份新增reporting_workspaces，保存底稿、事件和修订归档；旧备份兼容。恢复后保留历史状态与证据，但要求重新计算核验，不沿用导入前的签收授权。启动不替换既有科目、凭证或模型设置。管理员环境参数MAX_REPORT_WORKSPACE_REVISIONS默认500，范围10—10000，达到上限提示按年度/事项另存。
- [x] 最终后端及脚本621通过、3默认跳过；显式PostgreSQL专项5通过，全部旧模块独立脚本通过。缓存Docker PostgreSQL+真实Uvicorn HTTP验证保存、历史导出及v32恢复；三条Chrome流程、真实后端表单模式验证、前端构建、版本/契约同步及diff检查通过。浏览器业务测试使用隔离/合成数据，不冒充生产财务验收。
- [ ] 本次最终提交的CI、GHCR、自动预发布Release在推送后按完整SHA核对，服务器升级由运维窗口处理；本地通过不代表服务器已经部署。
- [ ] 精算参数、金融工具估值/PD/LGD及监管专用报送表不由本系统猜算；同控集团完整追溯重述、复杂持股期间分段等无完整桥接时仍阻断。实际企业事实、专业判断及最终报送需会计主管本人核验，filing_ready不会因自动计算或保存而自动变为true。

公开依据：[金融工具列报2017修订](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170907_2694118.htm)、[保险合同准则2020修订](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm)、[合并财务报表准则目录](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46248.htm)。具体模板附有原文标题、链接和适用条件；不以学习案例代替企业事实。


一套面向企业账套的财务记账 Web 系统，以 CW 的小企业科目和报表为现有基线，2.0 加入票据智能收集、分录规则候选与可选模型建议。系统支持复式记账、报表与账簿、审批、费用申请/报销、合同、税务、权限、备份及操作日志，也支持 Docker 一键部署与升级。企业信息中的执行准则和主营行业用于筛选规则候选；切换准则不会自动迁移既有科目或报表。

**两种部署形态,同一套代码**(由 `DEPLOY_MODE` 切换):

- **私有化(`private`,默认)**:单企业单机版,行为与传统单租户一致,隐藏租户/平台管理。
- **多租户 SaaS(`saas`)**:登录选租户、按租户行级隔离、平台管理后台(开通/停用租户、成员、套餐与到期)、访客自助注册与试用、首登页面设置超级管理员。

另内置**运行诊断**:采集运行日志,出错自动打包上传到共享 GitHub 仓库,便于远程排查。

> 数据模型源自《小企业会计财务原始记录.xlsx》;报表/账簿格式对齐税务报送与手工账官方模板。
> 设计蓝图见 [docs/BLUEPRINT.md](docs/BLUEPRINT.md),报表口径见 [docs/REPORTS.md](docs/REPORTS.md)。
> **开发接力 / 团队移交请看 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)**(全量功能、数据模型、API、开发历程与待办规划)。
> **微信小程序版**在独立仓库 [lsgoodlionel/CW-WX](https://github.com/lsgoodlionel/CW-WX),与本仓库共用同一后端;
> 两端共享契约与升级同步规则见 [docs/SHARED-CONTRACT.md](docs/SHARED-CONTRACT.md)。

---

## 2026-12-04 附注、财务责任人与合同制证（发布前验收已通过）

模型公开评估改为后台任务，重复点击复用在途任务，重新打开页面可查看已保存结果；管理员可配置单次调用超时1—60秒，默认20秒。首轮真实模型4例中正确2、调用失败2；连接测试不代表推理评估通过。

企业信息“人员与审批”中的会计主管、审核、记账和录入关联本账套员工及任职。历史姓名与任职唯一匹配时自动显示关联，不写启动数据；同名、离职或岗位冲突集中提示。财务核验由制表人提交，再由企业信息中关联的会计主管使用本人绑定账号复核，不能由管理员冒充。账务或披露改变后旧快照签收失效，实际签署仍由负责人员完成。

报表新增附注核验包：小企业按第86条八项、一般企业按列报准则章节组织资料，账内数值与凭证来源自动带入，未知事实不默认为零，提供Excel下载。银行、证券、保险新增专用核对目录和账内取数；合并模块提供明确控制范围及抵销证据的独立核对入口，以及两期一层非金融集团四表计算、现金与权益矩阵勾稽。保险组合、现金流、OCI及复杂取得控制权等数据不足时保持例外，核对结果不能直接作为正式法定报送。

合同专项支持明确成本法时段履约收入、履约成本结转、预计损失调整及平台卡代收分割，接入原件提取和一键批量制证。按原文补齐进度及前期台账的结构化回放中，官方案例完整草稿严格通过5/6、错误0、缺证据1；四项专项数值断言另计4/4。平台原例缺具体银行/现金借方，补匹配回单的合成测试可形成平衡草稿，不缩小独立分母。合同结算按合同明细借贷余额分别列资产负债，履约成本回收期和现金用途不清则提示例外。

备份v31新增披露事实、模型超时和财务责任人员工关联，并兼容旧v30。恢复后员工ID重分配会重连引用。新增核验包、专用表例外、合并导入及主管关联的Chrome流程通过。原披露焦点问题经用户授权的新窗口继续处理，已确认rc-select延迟恢复焦点抢走输入；修复后鼠标流程10/10通过，真实FastAPI隔离写入及刷新读回通过。最新测试与发布状态见[升级方案](docs/CW2-UPGRADE-PLAN.md)末尾记录，未将工作底稿或自动测试计作专业财务签收。

## 2026-12-04 自动发布与财务评估

CI验证任务全部成功后直接调用发布工作流，首次真实push已自动生成 [build-303938e35f84](https://github.com/lsgoodlionel/CW2.0/releases/tag/build-303938e35f84)。后续发布继续校验main及不可变提交，不覆盖旧标签。

管理员模型页新增固定公开案例推理评估，使用已保存配置，分别计正确、错误、弃答和失败，保留脱敏操作记录。6个财政部原文答案的独立程序评估当前严格通过2例、错误0例、未支持4例，另4个法规推导模型案例独立统计。结构化公开案例不等于真实票据识别率或独立财务签注。

行业报表补齐生物资产、投资性房地产、油气资产等净额与现金流归集，页面/Excel展示取数公式、来源及行业披露清单。按财会〔2026〕11号的分批生效年度检查格式，2027后须明确执行类别。现有非金融四表仍为核对版，金融保险专表、完整法定附注及合并报表尚未完成。验证证据及剩余事项见[升级方案](docs/CW2-UPGRADE-PLAN.md)。

## 2026-12-04 企业自动规则方案（已发布预发布版本）

财务规则模板默认进入“企业自动方案”，常用页面收敛为自动方案、适用规则包、科目覆盖和默认与例外版本。**适用规则包是按企业准则与行业自动匹配的系统默认业务规则；账套版本只用于企业特殊口径，不需要复制初始化。** 新建调整、模型反馈、法规与科目迁移放到高级入口，原有深链保留。

保存企业名称、税号、准则、行业及增值税身份时，系统自动补齐安全缺失的常规明细；已有账套首次自动制证也会准备。停用、自设、冲突和已有凭证不被覆盖，读取页面和恢复备份不触发本次准备。科目覆盖将全部父子科目的通用核验与真正可制证的业务模板分别列出，展示来源及业务条件，避免把“没有单一借贷模板”误当作尚未初始化。

本地完整后端 436 项通过、3 项默认跳过（显式 PostgreSQL 专项另 5 项通过）；新增 3 项政策变更专项已验证旧复核失效、重新复核后守卫通过。版本脚本及其 4 项测试、前端构建和 Chrome 页面配模拟 API 流程通过。此前 74 个模块独立运行及离线脱敏回放结果见[升级方案](docs/CW2-UPGRADE-PLAN.md)：51 组仍为 9 张字段完整草稿、8 组历史逐行弱标签吻合；混合批次仍为 12 张且重试幂等。不宣称识别率提高，真实财务标准答案、模型效果和线上用户流程仍待验收。

## 2026-12-04 官方科目补齐与安全调整

财务规则模板 → 科目迁移对照 → **补齐缺科目并调整官方编号**，按企业信息保存的准则生成新增、调整及待核对清单，默认选中安全项并联选腾号依赖。已有凭证引用不再一律禁用；含义、类别和余额方向一致时保留科目ID调整编码和名称。未使用且无已知业务引用的旧目录占号科目保留ID和名称，转为自定义编号腾号；已用、未知或含义不同的冲突仍须定位核对，不能覆盖或合并。

默认同步“原一级编码＋至少两位数字”的明细编码，自设编码保留。可展开查看逐项变化或关闭明细同步；明细ID、名称、父级关联及历史分录金额保留。账套规则与模型反馈的一级编码同步，受影响的未过账智能草稿需重新复核；此前有效的结算证据快照经校验后更新，原本失效的快照不自动签认。目录叠加财会〔2016〕22号“税金及附加”名称调整，原目录文本保留。企业目录金融专项可补建但默认停用；共同类双向余额等当前模型不支持的项保留待核定。

最新私有备份隔离恢复验证：81→88科目，新增7项、调整7项、同步9条明细编码；62凭证、148分录、138明细身份及金额、103文件哈希不变，报表、税务、账簿结果一致，66个小企业官方科目全部对应且重复预览无操作项。此为本地回放，未修改测试站账务；升级部署不会自动执行迁移。先备份，再由管理员核对预览确认。测试范围及剩余限制见[升级方案](docs/CW2-UPGRADE-PLAN.md)。

## 2026-12-04 真实附件回放与完整草稿守卫

使用测试站12月4日07:42的最新私有过滤快照，保留81科目、138明细、9往来、62凭证、100历史附件和3收集件，原始二进制仅在私有离线环境提取，一致性脱敏后作为新业务回放。新版评估保留官方迁移后的科目和明细启停、主体与明细引用、真实识别警告及税率；此前“保存成功”不再直接称作“字段完整”。报告及原件留仓库外，不调用外部模型。

本轮恢复已确认附件关系的优先处理，补识别取得新字段后可继续整组制证；已核对的往来单位可自动复用现有唯一启用的同名往来明细。原文明示免税、未税与价税合计相等且无冲突时可补零税额，星号或缺失不默认零。自动分录存在子科目却未唯一匹配时保留预填，并提示在企业信息或会计科目完成一次性对应设置；不猜银行户别。明示零税额与既有免税租赁专项已兼容，原费用化及期间条件继续核验。

同一v2方法、同一快照对照线上e047aff：51组原来保存14张、其中9张字段完整；本轮保存9张、9张字段完整，5张缺明细的草稿改为预填例外。97份混合原件原来保存14张/12张完整，本轮12张/12张完整，重试无重复。完整字段数没有增加，改进是阻止不完整草稿冒充完成。历史分录仅弱标签；字段完整不代表已财务签注。原有“13完整草稿”表述指保存成功，最新口径以此处为准。

`scripts/replay-new-business.py` 支持 `--output` 与 `--with-prior-ledger`。后者仅预览先前账务候选，排除目标、同附件、当日未来和未过账记录；因输入缺原核销快照和关系说明，不自动保存。智能收集现按原因汇总待处理组，已生成或已补件组默认折叠；“查看本组原件”补读跨批次的全部原件，完整读取后才切换到全部文件范围，只默认勾选未归属且可制证的原件。读取失败保留原选择，查看不会触发制证或确认业务事实。前端 Chrome 多文件回归与生产构建已通过；服务器尚未部署本次前端更新。详细结果、复现与未完成项见[升级方案](docs/CW2-UPGRADE-PLAN.md)。

## 2026-12-03 本企业交易角色与处理依据

**启动科目保护补丁。** 运维隔离恢复发现，已有账套调整官方编号/名称后，旧启动补种会再次加入旧 `6402 其他业务支出`。现仅在当前租户科目表为空时初始化默认科目；已有完整、部分、自定义或停用科目表都不再按旧种子补差。缺科目请通过科目覆盖/迁移预览显式确认。补丁不删除已经存在的任何科目，生产是否已有旧科目须先预览核对，不能直接清理。真实官方迁移后连续两次完整启动回归通过，服务器恢复及81科目保持性须由运维重新验证。

智能收集新增“本企业交易角色与处理依据”，根据当前企业名称、税号及原件明确的购销、收付、委托受托、纳税主体字段动态核对。税号优先，名称仅做空白/全半角规范化精确匹配；同名异税号和身份字段冲突阻止自动制证。合同和订单新增采购/供货、出租/承租等明确标签识别，不把甲乙方顺序当成购销关系。

交易身份和资金方向分别判断，再给出采购费用/资产、收入、往来结算、押金、借款本金、出资、预收预付、退款、税费和代收代付等候选。候选不替代收入确认、费用归期、抵扣、资产资本化或主要责任人与代理人的实质判断。页面显示依据、法规链接、例外与下一步；无需逐项配置企业角色。分录匹配和模型建议沿用统一角色结果，身份冲突不会由模型覆盖。

草稿预填、人工关联、批量自动制证、最终保存与过账复核均衔接身份核验；销方收入所附回单须核对本企业向同一客户收款。企业名称、税号或执行准则变化会使已复核的智能收集草稿要求重新复核。本轮复核指纹升级也要求此前已复核但未过账的智能草稿重新复核，已过账账务不改写。业务身份清楚仍须满足当前账套规则和证据条件，受托及第三方结算保留专项核验。

本地398项pytest通过、2项PG专项默认跳过；另显式运行SQLite/本机缓存PostgreSQL专项4项通过。前端构建及Chrome模拟接口流程通过。51组私有脱敏回放仍13组完整草稿、1组部分批量、8组逐行吻合，未把身份诊断改善计作自动制证率提高。详见[本轮升级方案](docs/CW2-UPGRADE-PLAN.md)。

## 2026-12-03 多附件上传与联合制证

智能收集支持一次选择多份文件，分段上传到同一批次后统一匹配业务。页面保留每份文件的成功、重复或失败结果；多附件形成一张草稿时仍留在收集页，便于核对全部原件。部分文件失败先补传，再处理整笔业务。

系统通过订单号、发票号、交易流水、报销单号和验收号查找关联，分别核对企业身份、金额、期间、付款、履约与可用科目规则。同额近日期、合同号和文件名相似只提示关联候选。勾选多份原件后可“手动关联同一笔业务”，先看缺件及分录预览，再确认关联。资料不足可只保存关联，补件后继续匹配；未制证的关联可取消。发票金额只累计一次，订单、回单和验收用于作证。已有凭证只补附件；记账凭证副本匹配本企业、编号、日期和借贷合计后定位原凭证，不重复入账。

界面最多选择100份，前端按最多3份或约12MB分段，单文件上限20MB；每段沿用同一批次。识别目前逐件执行，全部结果取得后统一归组。PDF仍按现有文本/OCR页数范围提取，不自动把一个混合PDF拆成独立票据。

本轮357项pytest通过、2项PostgreSQL专用测试默认跳过；前端构建和Chrome多文件流程通过。私有脱敏回放51组历史业务生成13组完整草稿、1组部分批量草稿，8组逐行一致。35组多附件业务中19组完整提出关联候选、2组部分、14组无候选；候选覆盖不代表财务自动通过率。历史样本仍缺部分付款、验收或税务依据，真实模型与新型票样财务验收未完成。流程与公开依据见[升级方案](docs/CW2-UPGRADE-PLAN.md)。

## 目录

- [核心特性](#核心特性)
- [功能详解](#功能详解)
- [多租户 SaaS 与平台管理](#多租户-saas-与平台管理)
- [权限与角色](#权限与角色)
- [运行诊断(日志采集与上传)](#运行诊断日志采集与上传)
- [登录与部署模式](#登录与部署模式)
- [技术栈与架构](#技术栈与架构)
- [数据模型](#数据模型)
- [页面与路由](#页面与路由)
- [API 一览](#api-一览)
- [环境变量](#环境变量)
- [部署](#部署)
- [升级](#升级)
- [数据备份与持久化](#数据备份与持久化)
- [本地开发](#本地开发)
- [运维](#运维)
- [设计约束与已知限制](#设计约束与已知限制)
- [项目结构](#项目结构)

---

## 核心特性

| 模块 | 能力 |
|---|---|
| 记账凭证 | 多行分录、科目下拉、实时借贷平衡校验、自动凭证号、**红字(负数)冲销**、**复制新建**、关联客户、凭证间关联(预收/挂账/核销/应收/冲销),列表同时显示凭证关联、关联合同数量与附件补齐状态;大额凭证可走审批 |
| 往来单位 | 企业客户/个人客户/供应商/往来单位(银行、平台、租赁等)分类维护、往来业务历史、与凭证联动 |
| 人员管理 | 灵活多级组织架构 + 员工档案(股东/管理层/普通员工);**支持一人多岗**(跨多部门兼任不同角色),部门可选已有人员添加兼职 |
| 附件管理 | 发票/银行回单/合同/完税证明/其他上传、类型可修改、在线预览(图片/PDF/文本)、下载 |
| 仪表盘 | 货币资金(现金/银行)余额、日/月/季/年周期切换、收支利润、往来款、缺附件凭证、税务联动审查紧凑提示、支出构成、趋势图；已过账红字分录按负数抵减原科目，总支出按成本费用净发生额计算，资产/负债/权益与官方资产负债表共用行次口径 |
| 会计科目 | 一级/二级多级管理(展开折叠、增改停用)、二级改名同步凭证、录入时自动新建二级(编号延续)、Excel 导入(带模板)/整表导出 |
| 财务报表 | 资产负债表/利润表/现金流量表(外部报送系统 .xls 模板),月/季/年切换,导出 Excel 或 A4 PDF |
| 会计账簿 | 六类账簿按已入账凭证自动生成,A4 Excel / 盖财务专用章 PDF 导出；凭证与附件按费用科目或日期归档，档案编号反查、预览与重新下载 |
| 审批流程 | 可视化设计审批流程(多步骤、审批人=员工/角色/部门负责人)、发起审批、我的待办、审批轨迹;作为报销等单据的通用引擎 |
| 费用申请 | **事前审批**:申请单(合同/常规费用/一般申请)+预计明细(退款可填负数)+**附件上传(合同/发票等)**,支持从历史单据复制新建;通过后可据此发起报销 |
| 费用报销 | **事后管理**:报销申请单+费用明细,可**关联事前费用申请**(自动带出事由与明细),支持复制历史单据;提交走审批流程,通过后一键生成记账凭证(借费用/贷银行);**申请附件自动同步到生成的凭证附件** |
| 合同管理 | 录入与管理合同(销售/采购/服务/租赁等)、复制历史合同生成新单、上传合同附件、**关联记账凭证**(一份合同对应多张分期收付款凭证) |
| 税务管理 | 记录与复制各税种申报结果(**国税/自然人**,印花税·增值税及附加·企业所得税·个人所得税等);**企业所得税月(季)度预缴申报表(A类 A200000)** 按账套自动计算并导出 Excel |
| 用户与权限 | **全站强制登录**(30 分钟无操作自动退出)+ RBAC(角色×权限矩阵、查看/新建/编辑/删除/审批/直录)、**按部门+职位授权预设**(一键填充/批量应用)、超级管理员 / 租户管理员 / 普通用户三级(见[权限与角色](#权限与角色))、修改密码 |
| 操作日志 | 全系统行为留痕(含**修改前后差异详情**),年历选择任意年份、直观查看字段变化、一键导出 PDF |
| 数据备份 | 整站数据(含附件、电子印章、租户与成员)一键导出 zip / 导入恢复;SaaS 下按当前租户作用域导出与导入,不影响其他租户 |
| 多租户 SaaS | `DEPLOY_MODE` 切换私有化/多租户;共享库 + `tenant_id` 行级隔离(SQLAlchemy 全局自动过滤,含 SELECT/UPDATE/DELETE);登录选租户、令牌携带并校验租户、科目/角色按租户唯一 |
| 平台管理 | 平台超管跨租户开通/停用/改名租户、管理成员与租户管理员、按租户初始化科目/角色/流程;首登页面设置超管(无默认账号) |
| 订阅 / 计费 | 租户套餐、状态(试用/正式/到期/停用)、到期日与用户数上限;到期/超额登录与写操作拦截;访客自助注册进入试用(真实支付网关留作对接点) |
| 运行诊断 | 采集运行日志;未捕获异常/500 自动打包上传共享 GitHub 仓库;超管可按日期查询并下载上传记录 |
| 部署运维 | Docker 一键部署、云端一行命令安装、一行命令自动升级(升级前自动备份);后端优先拉取 GHCR 预构建镜像(免服务器 pip 构建) |

---

## 功能详解

### 1. 记账凭证
- 一张凭证含多条分录(摘要、会计科目、明细科目、借方、贷方)
- **强制复式平衡**:保存时校验 `Σ借方 = Σ贷方`,前后端双重校验
- 凭证编辑页实时预览本张入账对营业收入、成本费用、银行存款与应交税费的增减；摘要为退款或冲减收入而金额方向相反时提示核对借贷栏与正负号
- 凭证号可留空自动生成(`记-YYYYMM-NNN`)
- 按日期区间、凭证号/摘要关键字、往来单位、科目(费用类型)、收支类型检索,分页列表;列表「关联」列分别展示凭证关联数量与关联合同数量;「附件」列按类型展示数量,「状态」列提示缺哪些必需附件
- **复制新建**:以某张凭证的摘要/科目/明细/金额为模板新建凭证(日期取当天、凭证号自动生成、不带附件与关联),适合每月重复凭证
- **大额凭证审批**:「企业信息」设置大额凭证审批阈值(0=不启用)后,超阈值且无「直录」权限的凭证保存为草稿,经「提交审批」通过后自动入账

### 2. 附件(原始单据)
- 每张凭证可上传多个附件,分类为**发票 / 银行回单 / 合同 / 完税证明 / 费用审批记录 / 其他**;已上传附件的类型可随时修改
- 凭证列表与编辑页按“本凭证 / 关联凭证 / 关联合同”标记每类附件的来源和数量;编辑页可查看、预览关联附件的原文件及所属凭证或合同。一般附件仍可结合关联资料判断是否齐全;只要本凭证有银行存款分录,系统即要求上传**本次交易的银行回单**,历史关联回单不能代替,缺件状态与仪表盘待办同步更新
- **在线预览**:图片直接渲染、PDF/文本内嵌预览,其他类型引导下载
- 附件随凭证删除级联清理,随数据备份一并导出/恢复

### 3. 会计科目
- 预置 81 个《小企业会计准则》标准科目,分为资产 / 负债 / 权益 / 成本 / 损益五类,带记账方向
- 支持新增自定义科目;已被凭证引用的科目改为停用(软删除)而非物理删除

### 4. 财务报表(官方格式)
按会小企官方模板生成,支持 **月报 / 季报 / 年报** 切换:

| 报表 | 表号 | 说明 |
|---|---|---|
| 资产负债表 | 会小企01表 | 期末余额 / 年初余额,双栏 53 行 |
| 利润表 | 会小企02表 | 32 行;列随类型切换(月季=本期/本年累计,年=本年累计/上年) |
| 现金流量表 | 会小企03表 | 22 行;对方科目归类法推导,期初/期末/净增加取账面现金 |
| 科目汇总表 | 页面/接口 | 试算平衡(借贷发生额与余额),不随报送模板 Excel 一起导出 |

- **一键导出 Excel**:复制 `backend/app/report_templates/` 中的月季报/年报 `.xls` 模板后填数,保留外部报送系统要求的 sheet 名、行列、合并单元格、列宽与边框;导出文件只含资产负债表、利润表、现金流量表三张报送表
- **A4 打印 PDF**:页面可预览并保存三张报表的打印版,按 A4 横向/纵向布局分页,含企业名称、负责人、期间与页码;方向设置保存在浏览器
- **取数口径**:财务报表、科目汇总、账簿、仪表盘金额类 KPI 与趋势均只统计 `posted` 已入账凭证;草稿/审批中凭证不进入财务数字
- **税务联动审查**:仪表盘以一行紧凑提示展示审查摘要,点击展开后查看提示明细;税务管理会交叉检查 `2221 应交税费` 明细余额、财务报表应交税费与税务申报记录,提示明细税种互抵、待申报仍有余额等异常
- 现金流量表推导口径详见 [docs/REPORTS.md](docs/REPORTS.md)

### 5. 会计账簿(按凭证自动生成)
六类账簿,按 **种类 + 年/月/季** 一键导出 Excel(可导单类或全套六 sheet):

账簿取数仅包含 `posted` 已入账凭证。可预览/下载 A4 账簿 PDF；企业信息处维护的财务专用章按 22×22 mm 实际尺寸覆盖企业名称文字。可在「导出账簿及凭证附件」按费用科目或凭证发生日期同时组织凭证和附件,预览多级目录与清单,点击文件查看内容,调整并保存科目目录名称,下载 ZIP。PDF/图片直接显示;账簿表格、文本和常见 Office 文件显示只读内容预览,较大表格展示前 150 行(完整原件保留在 ZIP)。每次导出一份总封面，每个费用科目或月份一份子封面；每张凭证打印件后紧随其附件。封面统计该范围的凭证、附件件数、类型和来源，并填入全宗号、目录号、案卷号及档案编号。导出记录保存不可变 ZIP，可凭档案编号反查清单、预览文件和重新下载；整站备份 v29 包含归档文件、租户电子印章、人工模型反馈及规则包停用配置。附件物理文件缺失时中止导出。

按科目归档时,费用与成本凭证优先按净发生额绝对值最大的费用/成本科目入目录，红字冲销仍归原费用科目；税费、资产采购和往来等没有费用科目的凭证按主要非现金业务科目归入「非费用业务」,无可用分录时进入「待核对」并在清单注明原因。附件标准文件名使用中文类型名(发票、银行回单等),目录设置允许调整任意科目。

打印件含日期、编号、摘要、科目、金额、电子附件份数与经办/稽核/记账/主管字段。正式作为会计档案使用前仍需单位完成原始凭证真实性审核、人员签署、纸质件装订或电子档案系统的长期保管及防篡改控制;ZIP 本身不代替这些管理程序。

| 账簿 | 说明 |
|---|---|
| 总分类账 | 各科目期初、借贷发生、方向、余额 |
| 金额三栏式明细账 | 按科目 + 明细科目 |
| 金额多栏式明细账 | 某科目按明细科目横向展开借方分析 |
| 数量金额式明细账 | 存货类科目(仅金额,数量列见限制说明) |
| 现金日记账 | 库存资金,含对方科目、收入/付出、结余 |
| 银行存款日记账 | 银行存款,同上 |

### 6. 操作日志
- **中间件自动记录**全系统数据变更(凭证/科目/附件/企业信息的增删改)与导入导出/下载行为
- 记录内容:操作类型、行为描述、摘要、状态码、耗时、来源 IP、时间
- 按 **类型 + 年/季/月** 查询,**一键导出 PDF**(内置中文字体,无需外挂字库)
- 年份可用日历自由选择;展开详情以字段、修改前、修改后展示

### 7. 数据备份 / 恢复
- 一键导出整站数据(企业信息、科目、凭证分录、附件文件,以及租户与成员关系)为单个 zip
- 一键导入 zip 快照整体恢复;兼容被系统自动解压后再压缩的嵌套目录结构
- 网页导入原始备份 ZIP 上限为 1 GiB；内置前端 Nginx 仅对 `/api/data/import` 放宽到 1100 MiB（含 multipart 开销），普通附件仍为 20 MiB。若部署了额外反向代理，还须对同一路径设置足够的请求体上限和恢复超时；超过 1 GiB 请联系管理员制定离线恢复方案。恢复会整体替换作用域内数据，务必先导出当前备份。
- SaaS 下在租户上下文中按当前租户作用域导出;恢复兼容旧版本备份(自动补齐默认租户/成员)
- **SaaS 租户内导入**只替换当前租户的业务数据:不清空全局用户/租户/成员表;同名已有账号沿用、不改密码与超管身份;新账号一律非超管;成员关系只增不删;当前租户订阅信息保留;多租户的全量备份拒绝导入(400)
- 备份携带租户订阅信息(套餐/状态/到期日/用户上限),整站恢复时一并还原

### 8. 客户管理与凭证关联
- 客户:名称、简称、税号、开票地址/电话、开户行/账号、联系人;往来业务历史(关联凭证 + 借方合计)
- 凭证可关联客户;凭证间可人工建立**预收款/挂账/核销/应收款/冲销**关系,双向显示相关凭证

### 9. 红字冲销
- 分录允许负数金额;一键「红字冲销」默认以操作当天日期生成金额取负的红字凭证,并自动建立「冲销」关联；需要时可指定其他冲销日期

### 10. 仪表盘与企业信息
- 仪表盘:货币资金(现金/银行/其他)期末余额、**日/月/季/年**周期切换、周期收支与净利润、应收/应付/应交税费、缺附件凭证、税务联动审查紧凑提示、支出构成、近 6 月趋势;金额类统计与本期凭证数按已入账凭证口径计算
- 企业信息:名称、税号、注册地址、电话、开户行/账号、成立日期、所属行业、会计准则、记账本位币、启用期间、法人及会计/审核/记账/录入人员

---

## 多租户 SaaS 与平台管理

由 `DEPLOY_MODE` 决定形态,**同一套代码**:

- **私有化(`private`,默认)**:只有默认租户(`id=1`),租户过滤对结果无影响,行为与单机版一致;不显示租户/平台管理入口。
- **多租户(`saas`)**:
  - **行级隔离**:业务模型统一挂载 `tenant_id`,SQLAlchemy 全局事件对 **SELECT/UPDATE/DELETE** 自动注入租户过滤;`db.get()` 主键取对象经 `tenant_get` 二次校验归属,防跨租户越权。科目编码、角色名按 `(tenant_id, …)` 复合唯一。
  - **登录选租户**:令牌携带并校验选定租户;用户属多个租户时登录返回可选列表供选择;非本租户成员/到期租户被拒。
  - **平台管理**(仅平台超管,`/platform`):开通/停用/改名租户、管理成员与租户管理员、编辑套餐/状态/到期/用户上限、对租户「重新初始化」补齐基础数据。新建租户自动按租户预置科目/二级科目/系统角色/审批流程/企业信息。
  - **订阅/计费**:租户 `status`(试用/正式/到期/停用)、`expires_at`、`max_users`;到期或超额时登录与写操作被拦截并提示;支付网关未集成,续费由平台超管在后台管理。
  - **自助注册**(`ALLOW_SELF_REGISTRATION=true`):访客可自助开通租户进入试用(`TRIAL_DAYS` 天)。
  - **首登设置**:无预置管理员时,首次访问页面引导创建平台超级管理员(设置后入口失效,防接管)。

## 权限与角色

参考「账套管理模式」(账套 = 租户),**只有两个层级 + 普通用户**,各一个名字、各归其位、互不越界(统一命名,不再有"平台管理员/平台超管"等重复叫法):

| 维度 | 超级管理员 | 租户管理员 | 普通用户 |
|---|:---:|:---:|:---:|
| 定位 | 平台级最高权限 | 本账套内的管理员 | 按授权操作 |
| 开通/停用账套、套餐与到期 | ✅ | ❌ | ❌ |
| 跨账套访问、平台运维、管理其它超管 | ✅ | ❌ | ❌ |
| 本账套全部业务模块(凭证/报表/…) | ✅ | ✅(仅本账套) | 按 RBAC |
| 本账套用户与角色授权管理 | ✅ | ✅(仅本账套) | ❌ |
| 本账套数据备份/恢复 | ✅ | ✅(仅本账套) | 按授权 |
| 设置某人为超级管理员 | ✅ | ❌ | ❌ |
| 受本账套订阅到期/停用约束 | 豁免 | 受约束 | 受约束 |

各主体的**产生与管理入口**(职责不重叠):

- **超级管理员**(`User.is_super_admin`,全局):只由「首登设置」「平台管理 → 超级管理员」维护;**「用户与权限」页不能创建或设置超管**。
- **租户管理员**(`TenantMembership.is_tenant_admin`):由「平台管理 → 成员」设置。
- **普通用户 + 角色**:在「用户与权限」页管理。该页**最高只到租户管理员**——不出现"超级管理员"任何设置;超管进入此页时也按租户管理员身份呈现。

实现要点:

- **超级管理员**:`user_has()` 恒放行;免成员/订阅校验;可登录任意租户。平台管理(`/api/platform/*`,含跨租户用户列表与设/取消超管——保留至少一个)与运行诊断(`/api/diag/*`)仅其可访问。
- **租户管理员**:由 `auth_mw` 按当前租户识别并挂到请求级用户;`user_has()` 对**本租户所有模块**豁免(含用户与授权管理),`me`/登录返回 `permissions: ["*"]` 使前端菜单一致。边界由令牌 `tid` + 成员校验保证:不可跨账套、不可访问平台/诊断、不可创建超管、受订阅到期约束。
- **普通用户**:RBAC 角色 × 权限点(`module:action`,`module:*` 展开为该模块全部动作),角色与权限按租户隔离。
- **私有化模式**(`DEPLOY_MODE=private`):`me.is_saas=false`,**不显示平台管理界面、无"平台"相关概念**;行为与单机版一致,系统管理员即 `is_super_admin`。

## 运行诊断(日志采集与上传)

- 内存环形缓冲默认采集运行日志(含 uvicorn),供出错时附带上下文;超管可无需外部令牌直接打包下载近期日志 ZIP。
- **未捕获异常 / 500** 自动打包 `traceback + 近期日志 + 元信息` 为 zip,经 GitHub Contents API 上传到共享仓库 `<PAPER_REPO>/<LOG_APP_SLUG>/logs/<UTC时间戳>_<签名>.zip`;按错误签名**节流去重**(冷却期内同类只传一次),后台线程执行,绝不阻塞或抛出。
- 凭据仅来自环境变量 `PAPER_REPO_TOKEN`(GitHub PAT),缺失则功能自动禁用(私有化默认不外传)。
- `PAPER_REPO_TOKEN` 必须单独填写有效令牌,不能把中文说明或 `#` 注释写入值;无效值会在诊断页显示配置提示,不会发起上传或历史查询。令牌值不会出现在页面或日志中。
- 超管在 `/diagnostics` 页查看采集与上传的独立状态、最近日志,并可本地打包下载;配置专用令牌后可手动上传并查看私有仓库记录。开发排查:`git clone` 该仓库看 `<slug>/logs/` 下的 zip。
- 私有仓库无法随安装包预置访问令牌。在 [GitHub 细粒度令牌页面](https://github.com/settings/personal-access-tokens/new) 为 `lsgoodlionel/paper` 创建仅授予该仓库 **Contents: Read and write** 的 PAT,在服务器交互终端运行 `sudo env APP_DIR=/opt/cw2 python3 /opt/cw2/scripts/configure-diagnostics.py` 并在隐藏输入提示中填写;不要把令牌放在聊天、命令参数或仓库。脚本验证仓库访问,备份并限制 `.env` 权限,重建后端,再以一份测试诊断包验证写入。
- **注意**:日志可能含敏感信息,该仓库应设为 private。

---

## 登录与部署模式

系统**全站强制登录**。初始管理员因部署模式而异:

- **私有化**:首次启动按 `.env` 的 `ADMIN_PASSWORD` 自动创建超管 `admin`(**请登录后立即改密**);`ADMIN_PASSWORD` 留空则同样进入首登设置。
- **SaaS**:默认**不预置任何账号**,首次访问页面创建平台超级管理员;之后超管在「用户与权限」建用户/角色,在「平台管理」开通租户与成员。
- 生产环境务必在 `.env` 设置随机 `AUTH_SECRET`。
- 登录后 30 分钟无任何操作,前端自动清除登录状态并返回登录页。
- RBAC:按模块×动作(查看/新建/编辑/删除/审批,及合同/税务/凭证的**直录 direct** 免审批)授权;合同/税务/大额凭证接入审批引擎,授权岗位可直录、未授权需审批。

## 技术栈与架构

| 层 | 技术 |
|---|---|
| 后端 | FastAPI · SQLAlchemy 2.0 · Pydantic v2 · PostgreSQL 16 |
| 报表/账簿导出 | openpyxl(Excel)· reportlab(PDF,内置中文 CID 字体) |
| 前端 | React 18 · Vite · TypeScript · Ant Design 5 · Recharts |
| 部署 | Docker Compose · Nginx(静态托管 + `/api` 反向代理) |

```
浏览器 ──▶ Nginx(frontend 容器) ──▶ /api ──▶ FastAPI(backend 容器) ──▶ PostgreSQL(db 容器)
                    │                                    │
              静态前端资源                          附件卷 /data/uploads
```

三个容器:`db`(PostgreSQL)、`backend`(uvicorn)、`frontend`(Nginx 托管前端 + 反代后端)。

---

## 数据模型

| 表 | 说明 |
|---|---|
| `company_info` | 企业基本信息(单例:名称/税号/地址/开户行/准则/本位币/人员等) |
| `accounts` | 一级会计科目(编码、名称、类别、方向、启用) |
| `sub_accounts` | 二级明细科目(隶属一级,编码=一级4位+顺序2位) |
| `customers` | 往来单位(类型:企业客户/个人客户/供应商/往来单位 + 开票信息/联系人) |
| `org_units` | 组织架构单元(可自引用多级) |
| `employees` | 员工档案(个人信息、持股比例、状态等) |
| `employee_positions` | 员工任职(部门+角色+职位,支持一人多岗兼职) |
| `vouchers` | 记账凭证(凭证号、日期、摘要、借贷合计、状态、客户、必需附件类型;`posted` 表示已入账并进入账簿/报表) |
| `voucher_entries` | 凭证分录(摘要、科目、明细科目、借方、贷方,允许负数红字) |
| `voucher_links` | 凭证关联(预收/挂账/核销/应收/冲销) |
| `attachments` | 附件(类型、原名、存储路径、MIME、大小) |
| `operation_logs` | 操作日志(类型、行为、摘要、状态码、耗时、IP、时间) |
| `tenants` | 租户(名称/编码/启用/套餐/状态/到期/用户上限);私有化仅默认租户 id=1 |
| `tenant_memberships` | 用户↔租户成员关系(是否租户管理员),唯一约束 `(user_id, tenant_id)` |
| `users` / `roles` / `role_permissions` / `user_roles` | 全局用户 + 按租户隔离的角色与权限点(RBAC) |
| `auth_presets` | 按部门+职位的授权预设 |
| `workflow_definitions` / `_steps` / `_instances` / `_tasks` | 审批流程定义/步骤与运行实例/任务 |
| `expense_applications`(+items) / `expense_claims`(+items) | 费用申请(事前)/ 费用报销(事后) |
| `contracts` / `contract_voucher_links` | 合同与其关联凭证 |
| `tax_filings` + 税务附表(`tax_adjustments` 等) | 税务申报记录与企业所得税附表数据 |

> **多租户隔离**:除 `tenants`/`tenant_memberships`/`users` 为全局表外,业务表均继承 `TenantMixin`(带 `tenant_id`),由全局事件自动过滤与回填;`CompanyInfo` 亦按租户各自一行。

**核心不变量**:每张凭证 `Σ借方 = Σ贷方`;报表/账簿均由凭证分录实时聚合,不做月末结转。

---

## 页面与路由

| 路由 | 页面 | 功能 |
|---|---|---|
| `/` | 仪表盘 | 货币资金余额、周期切换、收支利润、往来款、缺附件凭证、支出构成、趋势图 |
| `/vouchers` | 记账凭证 | 检索、分页、新建、删除、红字冲销 |
| `/vouchers/new`、`/vouchers/:id` | 凭证编辑 | 多行分录、红字冲销、客户/附件/关联 |
| `/customers` | 往来单位 | 分类维护、往来业务历史 |
| `/personnel` | 人员管理 | 组织架构 + 员工档案 |
| `/accounts` | 会计科目 | 一级/二级多级维护 |
| `/ledgers` | 会计账簿 | 六类账簿查看与导出 |
| `/reports` | 财务报表 | 官方三表 + 科目汇总预览,按外部报送模板导出 Excel |
| `/logs` | 操作日志 | 筛选查询,导出 PDF |
| `/contracts` | 合同管理 | 合同录入、附件、关联凭证、提交审批 |
| `/tax` | 税务管理 | 税种申报记录、附件、企业所得税报表 |
| `/expense-apply` · `/expense` | 费用申请 / 报销 | 事前申请与事后报销,走审批流程 |
| `/workflow` · `/approvals` | 流程设计 / 审批中心 | 设计审批流程、我的待办与审批轨迹 |
| `/users` | 用户与权限 | 用户/角色/权限矩阵、授权预设 |
| `/platform` | 平台管理(超管) | 租户与成员、套餐/到期(仅 SaaS 超管可见) |
| `/diagnostics` | 运行诊断(超管) | 诊断状态、最近日志、手动打包上传 |
| `/settings` | 企业信息 | 企业资料、纳税人身份、大额凭证审批阈值 + 数据备份/恢复 |
| `/about` | 关于系统 | 版本信息、在线查看/下载操作手册、问题反馈 |
| `/login` · `/register` | 登录 / 注册 | 登录(选租户)、访客自助注册(SaaS)、首登设置超管 |

---

## API 一览

统一前缀 `/api`。

```
# 系统
GET    /api/health
GET    /api/about                                  # 版本与关于信息

# 企业信息
GET    /api/company
PUT    /api/company

# 会计科目(一级/二级)
GET    /api/accounts            POST /api/accounts
PUT    /api/accounts/{id}       DELETE /api/accounts/{id}
GET    /api/accounts/tree                          # 一级+二级树
GET    /api/accounts/{id}/subaccounts              POST /api/accounts/{id}/subaccounts
PUT    /api/accounts/subaccounts/{sid}             DELETE /api/accounts/subaccounts/{sid}
GET    /api/accounts/export-excel                  # 导出完整科目(含一二级)
GET    /api/accounts/subaccounts/template          # 二级导入模板
POST   /api/accounts/subaccounts/import            # 批量导入二级

# 往来单位(企业客户/个人客户/供应商/往来单位)
GET    /api/customers?party_type=&keyword=   POST /api/customers
GET    /api/customers/{id}      PUT /api/customers/{id}   DELETE /api/customers/{id}
GET    /api/customers/{id}/vouchers          # 往来业务历史

# 人员管理(组织架构 + 员工档案)
GET    /api/personnel/org-units              POST /api/personnel/org-units
PUT    /api/personnel/org-units/{id}         DELETE /api/personnel/org-units/{id}
GET    /api/personnel/employees?role_type=&org_unit_id=   POST /api/personnel/employees
PUT    /api/personnel/employees/{id}         DELETE /api/personnel/employees/{id}

# 记账凭证
GET    /api/vouchers            GET /api/vouchers/{id}
POST   /api/vouchers            PUT /api/vouchers/{id}     DELETE /api/vouchers/{id}
POST   /api/vouchers/{id}/reverse            # 红字冲销
POST   /api/vouchers/{id}/submit             # 大额凭证提交审批
POST   /api/vouchers/{id}/links              DELETE /api/vouchers/links/{id}   # 凭证关联

# 附件
POST   /api/vouchers/{id}/attachments
GET    /api/attachments/{id}/download | /preview
PATCH  /api/attachments/{id}                 # 修改附件类型
DELETE /api/attachments/{id}

# 仪表盘
GET    /api/reports/dashboard?period_type=day|month|quarter|year&ref_date=

# 财务报表
GET    /api/reports/trial-balance | /income | /balance-sheet | /summary
GET    /api/reports/official?report_type=month|quarter|year&year=&month=&quarter=
GET    /api/reports/export-excel?report_type=...&year=...

# 会计账簿
GET    /api/ledgers/types
GET    /api/ledgers?ledger_type=&report_type=&year=&month=&quarter=&account_code=
GET    /api/ledgers/export-excel?ledger_type=all|<类型>&report_type=&year=...

# 操作日志
GET    /api/logs?action_type=&year=&month=&quarter=&page=
GET    /api/logs/export-pdf?action_type=&year=&month=&quarter=

# 数据备份
GET    /api/data/export
POST   /api/data/import

# 鉴权与首登/注册
POST   /api/auth/login                     # 登录(可带 tenant_id 选租户)
GET    /api/auth/me      POST /api/auth/change-password
GET    /api/auth/setup-state   POST /api/auth/setup        # 首登设置超管(零用户时)
GET    /api/auth/register-open POST /api/auth/register      # 自助注册(saas 且开放时)

# 用户与权限(RBAC)
GET/POST/PUT/DELETE /api/users              POST /api/users/{id}/reset-password
GET/POST/PUT/DELETE /api/roles              GET /api/auth/permission-catalog
GET/POST/PUT/DELETE /api/auth-presets      GET /api/auth-presets/resolve   POST /api/auth-presets/apply

# 合同
GET/POST/PUT/DELETE /api/contracts          POST /api/contracts/{id}/submit | /attachments
POST   /api/contracts/{id}/link             DELETE /api/contracts/link/{link_id}   # 关联凭证
GET    /api/contracts/by-voucher/{voucher_id}                                       # 凭证反查合同

# 税务
GET/POST/PUT/DELETE /api/tax/filings        POST /api/tax/filings/{id}/submit | /attachments
GET    /api/tax/audit                                    # 税务联动审查(2221 明细 × 报表 × 申报)
GET    /api/tax/report/cit-quarterly | /cit-annual | /vat-small            # 导出 Excel
GET    /api/tax/report/cit-quarterly/preview | /cit-annual/preview | /vat-small/preview
GET/PUT /api/tax/adjustments | /losses | /depreciations | /rd-deductions
GET/PUT /api/tax/accel-deprs | /salary-adjusts | /ad-medias | /preferences  # 各附表录入
GET    /api/tax/preference-options | /meta

# 费用申请 / 报销
GET/POST/PUT/DELETE /api/expense-apply      POST /api/expense-apply/{id}/submit | /attachments
GET/POST/PUT/DELETE /api/expense/claims     POST /api/expense/claims/{id}/submit | /attachments
POST   /api/expense/claims/{id}/make-voucher | /regenerate-approval-doc   # 生成凭证 / 补生成审批单

# 审批
GET/POST/PUT/DELETE /api/workflow/definitions
GET/POST /api/workflow/instances            GET /api/workflow/instances/{id}   GET /api/workflow/my-tasks
POST   /api/workflow/tasks/{id}/approve | /reject | /reassign
POST   /api/workflow/instances/{id}/cancel  DELETE /api/workflow/instances/{id}
GET    /api/workflow/approver-check | /meta

# 平台管理(仅平台超管)
GET/POST/PUT /api/platform/tenants          POST /api/platform/tenants/{id}/reprovision
GET/POST     /api/platform/tenants/{id}/members
PUT/DELETE   /api/platform/members/{id}
GET          /api/platform/users            PUT /api/platform/users/{id}/super-admin

# 运行诊断(仅超管)
GET    /api/diag/status | /recent           POST /api/diag/report
```

后端启动后可访问 `http://<host>:8000/docs` 查看交互式 OpenAPI 文档。

---

## 环境变量

在 `.env`(参见 `.env.example`)配置;Docker 通过 `docker-compose.yml` 透传。

| 变量 | 默认 | 说明 |
|---|---|---|
| `HTTP_PORT` | `8080` | 对外访问端口;生产前置 Nginx 时建议写成回环绑定,如 `127.0.0.1:18080` |
| `POSTGRES_USER/PASSWORD/DB` | finance | 数据库凭据(生产务必改密码;安装脚本首次安装会随机化;升级已有部署时保留 `.env` 原值) |
| `CORS_ORIGINS` | `*` | 允许跨域来源(同源部署可保持 `*`) |
| `REQUIRE_AUTH` | `true` | 全站强制登录 |
| `AUTH_SECRET` | 占位 | 令牌签名密钥,**生产务必改成随机串** |
| `ADMIN_PASSWORD` | `admin123` | 私有化初始超管密码;**留空则进入首登设置**(SaaS 一键默认留空) |
| `DEPLOY_MODE` | `private` | `private` 私有化 / `saas` 多租户 |
| `ALLOW_SELF_REGISTRATION` | `false` | 仅 saas:开放访客自助注册 |
| `TRIAL_DAYS` | `30` | 自助注册租户试用天数 |
| `ERROR_REPORT_ENABLED` | `true` | 诊断总开关(仍需 token 才真正上传) |
| `PAPER_REPO` | `lsgoodlionel/paper` | 诊断日志仓库(多应用共用,建议 private) |
| `PAPER_REPO_TOKEN` | 空 | GitHub PAT(该仓库 contents 写权限);**空则不上传** |
| `PAPER_REPO_BRANCH` / `LOG_APP_SLUG` | `main` / `CW` | 诊断上传分支 / 仓库内应用目录 |
| `ERROR_REPORT_COOLDOWN` | `600` | 同类错误上传冷却秒数 |
| `BACKEND_IMAGE` / `FRONTEND_IMAGE` | 验证部署后固定为当前提交或 Release 标签 | 单独执行 `docker compose` 也沿用已验证镜像；升级由 `deploy.sh` 切到新提交并在成功后更新 `.env` |
| `FORCE_BUILD` | `0` | 设 `1` 强制本地构建(自定义代码/离线) |
| `PIP_INDEX_URL` | 空 | 本地构建后端时的 PyPI 镜像源(慢速网络) |

---

## 部署

### 云端一行命令部署(推荐)

在全新 Ubuntu 云服务器上,一行命令自动完成「安装 Docker/git → 拉取代码 → 构建启动」:

```bash
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | bash
```

自定义端口 / 安装目录:

```bash
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | HTTP_PORT=80 APP_DIR=/opt/cw2 bash
```

部署完成后访问 `http://<服务器IP>:<端口>`(默认 8080)。非 root 用户需具备 `sudo`。如果通过 SSH 远程执行且 `sudo` 需要输入密码,请使用交互终端,例如 `ssh -t <host> 'curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | bash'`,或先登录服务器后执行脚本;非 TTY 管道里无法安全读取 sudo 密码。

> **已有 Nginx 前置的服务器**:不要让 Docker 直接绑定公网端口。先在部署目录 `.env` 设置 `HTTP_PORT=127.0.0.1:18080`,再由 Nginx 监听公网端口(如 8080/443)并反代到 `127.0.0.1:18080`。升级脚本检测到已有 `.env` 后会保留该端口绑定,不会再把它改回裸 `8080`。

> **连不上 GitHub / 报「502 Bad Gateway」或「语法错误 `<head>`」?** 说明 `curl` 取到的是错误页而非脚本(服务器到 raw.githubusercontent 的网络不稳)。改用 **jsDelivr 镜像**并「先下载再执行」:
>
> ```bash
> curl -fsSL https://cdn.jsdelivr.net/gh/lsgoodlionel/CW2.0@main/install.sh -o /tmp/cw-install.sh && bash /tmp/cw-install.sh
> ```
>
> 脚本内部拉取源码也已内置**超时 + 归档下载兜底**,git 不通时会自动改用 HTTPS 归档,不会卡死。

### 多租户 SaaS 一键部署

以多租户 SaaS 模式部署(登录选租户、平台管理后台、按租户隔离、可选自助注册):

```bash
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | DEPLOY_MODE=saas ALLOW_SELF_REGISTRATION=true bash
```

- **无默认管理员**:SaaS 部署不预置任何账号。首次访问 `http://<服务器IP>:<端口>`,登录页会自动进入 **「首次设置超级管理员」**,填写用户名/密码即创建平台超管并自动登录;该入口设置后即失效(防接管)。
- **可选参数**(前置于 `bash`):`HTTP_PORT=80`、`ALLOW_SELF_REGISTRATION=false`(关闭访客自助注册)、`ADMIN_PASSWORD=xxx`(显式预置超管、跳过首登设置)。
- 平台超管登录后可在**平台管理**开通/停用租户、设租户管理员、管理套餐与到期;**运行诊断**页可查看日志并手动打包上传排查仓库。

#### 后端镜像走 GitHub Releases/GHCR(稳定升级,免服务器 pip 构建)

`main` 的每次提交须先通过完整 CI；Release 工作流设计为在 CI 成功后发布不可变的 GitHub 预发布：当前 `VERSION` 首次出现时创建 `vX.Y.Z`，同版本的后续提交创建 `build-<提交 SHA>`。首次版本标签还会触发原生安装包和 GHCR 版本标签补齐；平时 GHCR 保留 `sha-xxxxxxx` 镜像标签。**截至 2026-12-02，GitHub 尚未观察到 `workflow_run` 自动触发此工作流**；当前须在 CI 成功后手动运行「发布 CW2.0 版本与提交快照」，它会再次核对当前 `main` 提交已有成功 CI。自动触发需另行排查，不能依赖它保证每次提交都发布。Release 只表示该提交完成自动检查，财务口径、迁移与生产试点须单独验收；部署脚本仍按实际 Git 提交固定镜像，发布 Release 不会自动改动运行中的服务器。版本号变更须同时更新 `VERSION`、后端、前端、Windows 打包版本及手册标注，CI 的 `scripts/check-version.sh` 会检查一致性。查看 [CW2.0 Releases](https://github.com/lsgoodlionel/CW2.0/releases)。

**镜像与提交契约**：`deploy.sh` 按仓库当前提交寻找 `sha-<前 7 位>` 的前后端镜像，因此 GHCR 在每次 `main` 提交后都发布两镜像，纯文档提交也不跳过；镜像带完整提交号标签。部署前须核对该提交的 CI 和双镜像发布都成功。发布失败时保留旧容器与 `.env` 固定标签，不用其他提交的镜像冒充当前源码。

升级时 `deploy.sh` 会先通过数据库网桥验证当前 `.env` 的账号密码,再按当前 Git 提交的 `sha-xxxxxxx` 标签或对应 Release 的 `vX.Y.Z` 标签拉取 GHCR 镜像。已有服务拉取失败时会停止并保留旧容器;需要服务器本地构建时显式使用 `FORCE_BUILD=1`。新装环境拉取失败可回退本地构建。服务健康、前后端镜像 ID 和版本全部核对通过后，脚本原子更新 `.env` 中的两个镜像标签并记录 `.deployed_sha`；因此后续单独执行 `docker compose` 不会回退 `latest`。升级失败时 `.env` 保留旧标签并尝试恢复旧容器；外部环境变量指定不匹配当前提交或 `.env` 使用非 CW2.0 镜像时，脚本会停止并提示人工核对。

服务器上的 `HTTP_PORT=8080` 会让 Docker 前端监听所有网络接口；不能只凭 UFW 状态判断它不对外开放。当前 Ubuntu VM 延续了这一监听方式，反向代理及回环绑定调整由该 VM 的运维任务处理，改动前须核对现有访问路径。

若预检提示数据库密码认证失败,**不要删除数据库卷或反复重建容器**。PostgreSQL 数据卷中的账户密码不会因修改 `.env` 自动更新;先核对现有账户并安全统一凭据。运行中的数据库容器初始化环境与 `.env` 不一致时,预检以实际密码认证结果为准,不会显示密码值。

> **一次性设置(启用免鉴权拉取)**:首次 CI 发布后,打开 <https://github.com/lsgoodlionel?tab=packages> → 分别进入 `cw2-backend`、`cw2-frontend` → **Package settings → Change visibility → Public**。设为公开后,服务器即可免登录拉取预构建镜像。
>
> 若暂不公开镜像:已有服务会保持运行并停止升级;需要显式本地构建时,可先在服务器 `.env` 设置 PyPI 镜像源再执行 `FORCE_BUILD=1`:
>
> ```bash
> cd ~/CW && echo 'PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple' >> .env && FORCE_BUILD=1 ./deploy.sh
> ```
>
> 如果本地构建拉 Docker Hub 基础镜像时出现 IPv6 reset(例如 `node:24-alpine ... read tcp [IPv6]->[2600:...]:443: read: connection reset by peer`),脚本会提示 IPv6 诊断方向。处理原则是优先使用 GHCR 预构建镜像;必须本地构建时,在服务器网络层临时禁用 Docker 到 Docker Hub 的 IPv6 或配置可审计的 IPv4 优先策略后重试,不要把服务器专属 `/etc/hosts` 写入通用部署脚本。

### 本地桌面(Windows / macOS)一键安装客户端

个人电脑上把系统当"本地客户端"用。前置:先安装 **Docker Desktop**(<https://www.docker.com/products/docker-desktop/>)。脚本会自动下载代码 → 构建 → 启动 → 打开浏览器;再次运行即"更新并启动"(数据保留在 Docker 数据卷,不丢)。

**macOS**(终端一行,推荐):

```bash
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install-mac.command | bash
```

或下载 [`install-mac.command`](install-mac.command) 后右键 → 打开(首次需在"系统设置 → 隐私与安全性"允许)。

**Windows**:下载 [`install-windows.bat`](install-windows.bat) 后**双击运行**(Windows 10+ 自带 `curl`/`tar`,无需额外工具)。

macOS 安装器使用独立的 `~/CW2.0` 目录、`cw2-mac` Compose 项目和 `http://localhost:18080`，只监听本机。首次管理员账号为 **admin**，随机初始密码保存在该目录的 `.env` 的 `ADMIN_PASSWORD` 字段；请登录后修改。更新时若容器已运行，安装器先导出并校验备份。停止服务可在安装目录执行 `docker compose stop`。当前 Mac Docker 实机启动尚未验收，详见下方开发进度。Windows 安装器仍使用其自身配置，首次登录信息请以安装器实际输出为准。

### 无需 Docker 的原生安装包(Windows / macOS / Linux)

把整个系统打包成**单个可执行文件**:一个进程同时提供后端 API、托管前端页面、用 **SQLite** 存数据(放到用户数据目录),运行后自动打开浏览器。**无需安装 Docker、Python 或数据库**。

- **获取**:在 GitHub Releases 下载对应平台的 `CWFinance`(Windows 为 `CWFinance-windows.exe`),双击运行即可。首次运行会在用户数据目录创建 SQLite 库并初始化(初始账号 admin / admin123)。
- **自行构建**(在目标操作系统上,需 Node 24+ 与 Python 3.11+):
  - macOS / Linux:`./packaging/build-native.sh` → 产物 `dist/CWFinance`
  - Windows(PowerShell):`./packaging/build-native.ps1` → 产物 `dist\CWFinance.exe`
- **数据位置**:Windows `%APPDATA%\CWFinance`、macOS `~/Library/Application Support/CWFinance`、Linux `~/.local/share/CWFinance`(含 `cw.db` 与 `uploads/`)。可在「企业信息 → 数据备份」导出迁移。

> 原生版适合**单机/单人**离线使用;多人并发或服务器部署仍推荐 Docker(PostgreSQL)版。二者数据可通过备份 zip 互导。
> 三平台可执行文件由 GitHub Actions(`.github/workflows/native-build.yml`)在打 `v*` 标签时自动构建并发布。

### 本地 Docker 部署(开发/自定义)

```bash
cp .env.example .env        # 按需修改端口/密码
docker compose up -d --build
# 访问 http://localhost:8080
```

或在已克隆的仓库目录执行 `./deploy.sh`(自动生成随机数据库密码的 `.env` 并起栈)。

> 生产建议:前置反向代理(Nginx/Caddy)配置 HTTPS 与域名,并在 `.env` 收紧 `CORS_ORIGINS`。

---

## 升级

**安装与升级是同一条命令**——脚本自动识别:已部署则升级(自动定位目录、升级前备份、保留数据卷),未部署则首次安装。

```bash
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | bash
```

升级流程:**自动定位部署目录 → 保留已有 `.env` 端口与数据库凭据 → 升级前自动备份 → 拉取最新代码(git,失败回退 HTTPS 归档)→ 重建重启(保留数据卷,数据不丢)→ 健康检查**。后端优先拉取 GHCR 预构建镜像,不在服务器跑 pip。

> 兼容:旧的 `upgrade.sh` 仍可用,它会转调最新的 `install.sh`。
>
> **务必用管道或先下载执行,不要让脚本读丢自身**:`curl ... | bash` 已修复(备份步骤切断 stdin)。若服务器 raw 报 502/取到错误页,用镜像先下载再执行:
> ```bash
> curl -fsSL https://cdn.jsdelivr.net/gh/lsgoodlionel/CW2.0@main/install.sh -o /tmp/cw.sh && bash /tmp/cw.sh
> ```

自动定位失败时显式指定目录;`FORCE=1` 可在代码已最新时强制重建:

```bash
APP_DIR=/opt/cw2 bash -c "$(curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh)"
```

也可在仓库目录内运行 `./install.sh`(或兼容的 `./upgrade.sh`)。数据库表结构变更在启动时自动迁移。
`HTTP_PORT` 支持写成 `host:port`(如 `127.0.0.1:18080`),健康检查会自动取其中的端口。已有部署升级时,脚本默认忽略外部传入的 `HTTP_PORT`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_DB`、`DEPLOY_MODE`、`ALLOW_SELF_REGISTRATION`、`ADMIN_PASSWORD`、`PIP_INDEX_URL`,以部署目录 `.env` 为准;如需修改,先编辑 `.env` 再运行升级。

> **多租户(SaaS)升级注意**:
> - 升级用**不带参数**的 `curl … | bash` 即可——它只升级,不改 `.env`(`DEPLOY_MODE=saas` 等配置原样保留)。**升级时不要再带 `DEPLOY_MODE`/`ADMIN_PASSWORD` 等参数**,以免覆盖已有配置。
> - 升级前会自动生成**全量备份**(含所有租户与成员)到 `backups/`。
> - 脚本发现服务器有未提交的受跟踪代码改动、自动备份失败或无法安全快进时会停止并保留现场；不会执行 `git reset --hard`。
> - 部署在非常见目录(非 `$HOME/CW2.0`、`/opt/cw2` 等)时,升级请带 `APP_DIR=/你的目录` 以确保正确定位、避免误装成新实例。

### 一键卸载(停用服务 + 删除数据)

在服务器上一行命令卸载(**危险操作,不可恢复**;管道运行需显式确认 `ASSUME_YES=1`):

```bash
ASSUME_YES=1 bash -c "$(curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/uninstall.sh)"
```

卸载流程:**卸载前把数据导出到仓库目录之外做一次安全备份**(`$HOME/cw-uninstall-backups/`)→ 停止并删除容器 → 删除数据卷 `db_data`(数据库)与 `uploads`(附件)→ 删除本地构建镜像。

在仓库目录内运行 `./uninstall.sh` 会以交互方式要求输入 `yes` 确认。可选环境变量:

| 变量 | 作用 |
|------|------|
| `ASSUME_YES=1` | 跳过确认(管道/非交互卸载必须设置) |
| `NO_BACKUP=1` | 跳过卸载前备份 |
| `PURGE_DIR=1` | 连同代码目录一起删除(默认保留) |
| `KEEP_IMAGES=1` | 保留本地构建镜像 |
| `APP_DIR=/路径` | 自动定位失败时显式指定部署目录 |

> 重装后可在「数据备份」页导入卸载前保留的备份 zip 恢复数据。

**升级后界面没显示新功能?** 多为容器未重建或浏览器缓存,依次尝试:

```bash
# 1) 强制重建容器(即使代码已是最新)
curl -fsSL https://raw.githubusercontent.com/lsgoodlionel/CW2.0/main/install.sh | FORCE=1 bash
# 2) 浏览器强制刷新:Ctrl+Shift+R(Mac 为 Cmd+Shift+R),或用无痕窗口
```

验证后端是否已更新:`curl -s localhost:8080/api/ledgers/types` 有 JSON 输出即为新版。

---

## 数据备份与持久化

- **数据库**:Docker 卷 `db_data`
- **附件文件**:Docker 卷 `uploads`(后端容器 `/data/uploads`)
- **应用级备份**:企业信息页「数据备份/恢复」一键导出 zip(含附件),或调用 `GET /api/data/export`
- 升级脚本会在升级前自动导出一份 zip 到 `<部署目录>/backups/`

> 停止服务用 `docker compose down`(**保留数据**);仅 `docker compose down -v` 会清空数据卷。

---

## 本地开发

后端(需 Python 3.10+):

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# 本地用 SQLite 快速试跑:
DATABASE_URL="sqlite:///./dev.db" UPLOAD_DIR="./uploads" uvicorn app.main:app --reload
```

前端:

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173,/api 自动代理到 :8000
```

测试(每个模块是自包含脚本,使用内存 SQLite;PR 与推送 main 时由 `ci.yml` 自动运行):

```bash
cd backend
for f in tests/test_*.py; do python -m "tests.$(basename "$f" .py)" || break; done
```

API 冒烟(对运行中的后端走完登录、凭证、报表/账簿/日志导出与备份往返;CI 中连接 PostgreSQL 16 运行):

```bash
python scripts/smoke-api.py http://127.0.0.1:8000 admin admin123
```

---

## 运维

```bash
docker compose ps                # 查看容器状态
docker compose logs -f backend   # 查看后端日志
docker compose down              # 停止(保留数据卷)
docker compose down -v           # 停止并清空数据(慎用!)
```

---

## 设计约束与已知限制

- **复式平衡**:每张凭证 `Σ借方 = Σ贷方`,前后端强校验
- **实时聚合**:报表/账簿基于凭证分录实时计算,无需月末结转
- **鉴权**:全站强制登录 + RBAC;私有化单租户 / 多租户 SaaS 由 `DEPLOY_MODE` 切换
- **多租户隔离**:私有化(单租户)下过滤对结果无影响;SaaS 已覆盖 SELECT/UPDATE/DELETE 与 `db.get` 二次校验。支付网关未集成(续费由平台超管管理);`CompanyInfo` 已按租户各自一行
- **现金流量表**:采用对方科目归类法近似分类,期初/期末/净增加额与账面现金一致(详见 [docs/REPORTS.md](docs/REPORTS.md))
- **数量金额式明细账**:当前分录无「数量/单价」字段,该账簿仅列示金额、数量列留空
- **操作日志范围**:记录数据变更与导入导出/下载等有效行为,不记录纯浏览类 GET

---

## 项目结构

```
CW/
├── backend/                     FastAPI 后端
│   ├── app/
│   │   ├── main.py                  应用入口 + 中间件 + 异常处理 + 路由注册
│   │   ├── config.py / database.py  配置与数据库会话
│   │   ├── models.py                ORM 模型(业务表挂 TenantMixin)
│   │   ├── tenant.py                多租户隔离(上下文 + 全局过滤/回填 + tenant_get)
│   │   ├── tenant_provision.py      新建租户按租户初始化科目/角色/流程
│   │   ├── subscription.py          订阅到期/配额判定
│   │   ├── auth_svc.py / auth_mw.py 令牌/权限目录 与 鉴权中间件(设租户上下文)
│   │   ├── diag.py                  运行日志采集 + 出错打包上传 GHCR/GitHub
│   │   ├── seed_accounts.py         81 个科目种子
│   │   ├── reports_cn.py / report_excel.py    官方报表计算与 Excel 导出
│   │   ├── ledgers.py / ledger_excel.py       六类账簿生成与导出
│   │   ├── tax_report.py            企业所得税季报/年报及附表
│   │   ├── oplog.py / oplog_pdf.py  操作日志中间件/查询与 PDF 导出
│   │   ├── init_db.py               建表 + 迁移 + 种子(含唯一约束/tenant_id 迁移)
│   │   └── routers/                 company/accounts/vouchers/attachments/reports/
│   │                                ledgers/logs/data_io/customers/personnel/workflow/
│   │                                expense/expense_apply/auth/users/presets/about/
│   │                                contracts/tax/platform/diag
│   ├── requirements.txt
│   └── Dockerfile                   pip 超时/重试 + 可选 PIP_INDEX_URL 镜像
├── frontend/                    React 前端
│   ├── src/pages/                  Dashboard/VoucherList/VoucherEdit/Customers/Personnel/
│   │                               Accounts/Ledgers/Reports/Workflow/ApprovalCenter/
│   │                               ExpenseApply/Expense/Contracts/Tax/Logs/Users/
│   │                               Settings/PlatformAdmin/Diagnostics/About/Login/Register
│   ├── public/manual.html          用户与管理员操作手册(「关于系统」页在线查看/下载)
│   ├── src/shared/                 共享契约(自动生成,勿手改)
│   ├── nginx.conf                  静态托管 + /api 反代
│   └── Dockerfile
├── shared/contract/             Web 与小程序的共享契约(models.generated.ts 由后端 OpenAPI 生成)
├── docs/                        蓝图、报表说明、多端同步、官方模板
├── .github/workflows/           ci.yml(PR 检查:后端测试/前端构建/镜像构建)· project-sync.yml(同步 Project 执行看板)· docker-images.yml(构建推送 GHCR)· native-build.yml(原生包)
├── docker-compose.yml           三容器 + 镜像/构建参数透传
├── install.sh                   云端一键安装(透传 DEPLOY_MODE 等)
├── deploy.sh                    优先拉 GHCR 预构建镜像,失败回退本地构建
├── upgrade.sh / uninstall.sh    一键升级(自动定位+备份)/ 卸载
└── .env.example
```

---

## 许可

内部自用项目。如需商用或二次开发,请自行评估《小企业会计准则》适配性与合规要求。

## CW2.0 开发状态

本目录从 CW v1.0.18 主线建立，用于集成 Invoice Sorting 的票据识别和自动归属能力。整体设计见 [CW2.0 升级方案](docs/CW2-UPGRADE-PLAN.md)，开发分工和上游同步机制见 [并行开发计划](docs/CW2-MULTI-AGENT-PLAN.md)。GitHub Actions 每日检查 CW 原仓库主线更新并创建同步 PR，合入前运行 CW2.0 验证。

### 当前开发里程碑

已接入智能收集接口与界面。支持 PDF 文本层、常见发票 XML 字段、图片及扫描 PDF OCR、OFD 内 XML 基础提取，保存原件并按账套哈希判重。收集批次可创建、结束和回读进度；版本 29 ZIP 备份包含批次、收集原件、报销归属、财务规则版本、规则包停用配置、复核记录及人工模型反馈，恢复后智能制证必须重新复核；旧版本 26–28 可恢复。管理员可以按账套配置兼容 OpenAI 接口的地址、模型和加密密钥，并测试模型列表连通性，默认地址为 `https://newapi.lsgood.cn:15008/`；跨 `AUTH_SECRET` 恢复时需重新填写密钥。页面按需请求科目候选，返回值仅限本账套启用科目。当前源码版本号为 `2.0.0`，按 CI 成功提交发布预发布快照，仍需真实票样、财务口径和试点验收。

Invoice Sorting `main=3c9cf89` 的受版本控制源码另存于 [上游源码快照](upstream/README.md)，供移植规则与回归时对照。

### 第二阶段当前进度

收集页可选择文件、查看归组与已有凭证/报销候选，并在人工核对后补到已有凭证或指定报销单，也可携带所选原件进入凭证页面填写分录并生成智能草稿。报销归属支持手动指定目标、同目标幂等重试和跨账套/重复票校验。识别支持票号/代码、购销方、项目、价税和明确服务所属期；银行回单可提取交易日期和交易金额，记录为付款材料而不冒充发票。PDF 文本层缺关键字段时补一次 OCR，数电票星号项目行可作为业务标签证据。开票日不作为业务日期。批次结束会持久记录自动分组任务状态及组快照，失败可显式重试，超时运行任务可恢复；同额异单不自动归属。完整票种识别、OCR 字段坐标和无人值守任务调度仍未完成。

### 第三阶段当前进度

智能制证草稿有来源标记和人工复核快照，凭证页面可保存草稿、复核并确认过账。原件缺失或篡改、强证据重复发票、分录或附件变化会阻止过账并要求重新核对；银行分录还须有本凭证回单。含智能收集原件的已审批报销单生成待复核草稿并保留来源关联，普通报销沿用 CW 原流程。管理员可为当前账套创建、批准和停用绑定企业税号的版本化多行财务模板；批准时需确认会计口径并填写说明，同条件冲突、企业税号变化或科目停用会阻止使用。初始化数据库会幂等预置 152 条系统模板。企业信息中的执行准则与主营行业决定自动候选范围；本账套批准版本优先。管理员可停用系统候选，或从智能收集结果跳转到财务规则页创建覆盖版本。系统规则仅输出分录草案，由草稿页按证据填金额，不自动过账；税务、业务用途和结算证据仍需核对。当前 81 个一级科目及现有报表以 CW 原账套为基线，不等同于完整企业会计准则科目与报表体系，切换准则不会改写历史账务。接口包括 `GET /api/financial-rules/packs`、`PUT /api/financial-rules/packs/{code}` 和历史目录 `GET /api/financial-rules/presets`。收集页预览仍留空金额。内置规则与模型只给主业务科目候选，泛租赁或用途不明的燃油不会由模型猜测具体科目。模型建议仅在本账套批准版本、适配系统规则包与内置窄规则均无候选、人工选定受控业务场景且账套管理员启用密钥后调用；审核员可记录采纳、修正或拒绝，管理员可下载仅含受控标签与科目计数的 `GET /api/financial-rules/model-feedback/export` 脱敏包。反馈不会自动发布财务规则。4 份真实单页 PDF 的 11 个独立核对字段本地提取均匹配，样本量和票种不足以证明整体准确率；真实模型调用曾连续两次返回 `openai_error`，尚未评估。完整税务与结算口径、无人值守任务调度、Mac Docker ARM 试点及正式 2.0 发布仍未完成。迁移演练工具见 `scripts/rehearse-migration.py`。

只读样本评估工具为 `scripts/evaluate-intake.py`。样本和 JSON 清单应放在仓库外的受限目录；清单每项使用相对于清单目录的 `file`，可选 `sample_type`、`expected_fields`、`expected_account_code`、`gold_reviewed`、`company_name`、`company_tax_id`、`business_context` 和 `allowed_accounts`。`gold_reviewed=true` 仅用于已由财务复核的科目标准答案。运行 `PYTHONPATH=backend backend/.venv/bin/python scripts/evaluate-intake.py /仓库外目录/manifest.json` 只输出总体、票种、分字段和已复核科目汇总，不输出原始票据；`sufficient_for_acceptance` 的 100 票、50 份已复核科目答案、4 种票类只是最低样本充分性提示，仍需按业务场景和企业分层。真实模型评估需管理员完成测试系统配置，并通过环境变量 `CW2_EVAL_MODEL_API_KEY` 提供密钥，再附加 `--model deepseek-v4-pro-qwen3.5-9b-local`；传给模型的仍只是受控业务标签。当前 11 项标注只覆盖 4 份单页 PDF；科目没有独立标准答案，不能计算模型建议准确率。

### 财务规则原文资料库与科目对照

「财务规则模板 → 法规原文与科目对照」提供 8 份经校验的财政部 PDF：小企业会计准则正文及 85 页附录、企业收入准则、增值税会计处理规定、会计信息化工作规范、会计软件基本功能和服务规范，以及财会〔2019〕6 号的一般企业报表格式两种适用版本。可按准则/主题分类、预览、下载并核对官方地址及 SHA-256。初始模板和系统规则包可跳到相关原文页；原文定位并不证明具体分录已适合本账套。

系统启动时幂等预置独立于租户账簿的 `financial_account_presets` 原始目录，提供小企业准则附录 66 个一级科目与企业准则 2006 年应用指南附录 156 个一级科目的只读对照。企业目录源自[商务部法规库收录的财会〔2006〕18 号应用指南](https://policy.mofcom.gov.cn/claw/clawContent.shtml?id=13655)，属于历史基线，必须结合财政部后续准则和应用指南核对，不能独立当作 2026 年完整现行科目表。企业可按一般、科技、制造、商贸、服务、金融、保险、建筑、农业、能源、租赁筛选候选科目；该筛选不自动启用科目。对照显示同码异名、同名异码、缺项和已被凭证引用的冲突，供迁移预演使用。旧 CW 81 个科目混合了不同体系，例如 `6602 管理费用` 对应小企业附录 `5602 管理费用`，不能自动改名或重编号。当前会小企 01/02/03 报表只适用于小企业准则账套；企业准则账套会阻止生成该格式的报表。企业准则现行完整科目/明细科目、正式报表映射及旧账迁移尚未验收。API：`GET /api/financial-rules/references`、`GET /api/financial-rules/standard-accounts?standard=enterprise`、`GET /api/financial-rules/account-pack?standard=enterprise&industry=construction`。

### 智能收集自动预填与待复核草稿

上传或选择文件后，收集页自动刷新归组、科目候选和适配分录规则；可用「上传并预填草稿」直接进入凭证填写页，或对证据组点「一键生成待复核草稿」。`POST /api/intake/groups/draft-proposal` 汇总原件、企业税号、已批准/系统规则、唯一匹配往来单位、业务日期与票面金额，返回完整字段及待补项；多次分析只覆盖空白或上次自动填入的分录，保留人工编辑。`POST /api/intake/groups/auto-draft` 仅在唯一发票、唯一证据组、明确业务场景、匹配往来单位、业务日期、可信金额和唯一平衡规则均具备时保存草稿；重复请求返回同一草稿。付款回单作为 `receipt` 附件，草稿仍须独立人工复核才可过账。开票日期不自动成为凭证日期；含税分录没有明确金额依据时不会推断进项税抵扣或按价税合计编造费用金额。

可选模型只在规则和内置窄规则无结论时使用受控业务标签辅助给出主业务科目，不能自动补出借贷全套分录。审核过的模型反馈在相同原件、相同标签/角色/事件下可复用；跨原件须至少三份一致且无拒绝反例，仍只是候选，不自动形成永久财务规则。账户、金额、财务期间和业务凭据不足时明确进入人工补全页。

管理员在财务规则模板 → 科目覆盖 → 预览并补齐行业明细，一次补齐通用及制造、商贸、科技或服务行业建议。已有、停用及父科目不兼容项跳过。企业准则在财务报表可查看一般非金融企业归集底稿及科目汇总，借正贷负，未分配项逐项列示。底稿含结转，尚不能正式报送。数电票新增按购销栏坐标识别，适用于新解析的原件。 本地复测用 `backend/.venv/bin/python scripts/evaluate-backup.py /私有路径/备份.zip`，只对可信单账套备份运行。清单工具按内容去重，复核票种限定普票、专票、回单、铁路客票、航空行程单、税票、订单。

2026.12.5 版预置 152 条模板，其中 144 条为有条件的自动候选（小企业 74、企业 70）。先在企业信息设置税号、准则和行业，在科目覆盖页补齐兼容明细。上传发票、银行回单、支付凭证、订单、合同、税票或客票。未封批且未归属的原件可重新识别，保留字段差异。购销双方与收付方向、金额一致且日期相近时可建议归组。单张回单可先预填，需核实用途与到账。员工垫付选择对应报销用途。系统采购或费用模板有明确税额时，可在草稿页逐票确认不抵扣并带入含税金额。支付截图不代替银行回单。历史同大小附件哈希一致会提示已有凭证并阻止一键保存。 [阶段验收](docs/CW2-UPGRADE-PLAN.md)

2026.12.5 共 152 条模板，144 条为条件候选（小企业 74、企业 70）。智能收集新增 DOCX 合同、完税证明表格及外文小票。合同或订单可选择采购全额预付未交付、办公用品本期已领用未付款不抵扣。单税种缴清须核对计提及回单，滞纳金另拆。勾选同一销方多张购方发票，点“合并所选原件预填”，确认业务日期，逐票选择不抵扣或已核实本期全额抵扣。一般纳税人先在科目覆盖补齐进项明细。合并付款需单张全额回单。红票可核对原凭证并预览全额反向草稿，须有已关联原凭证的蓝票。原分录含税费、部分冲销或原件不齐转人工。跨期先核对计提，在凭证页“预付服务按月分摊”可下载整月均匀受益底稿，已摊余额需自行核实，不自动过账。

### 企业设置与规则联动

在企业信息的登记资料保存主营行业、企业名称和税号，在财税设置保存执行准则和纳税人身份。准则与纳税人身份独立。系统按已保存的准则、行业重新筛选候选，账套批准版本优先。企业信息、会计科目、财务规则共用“预览并补齐行业明细”，确认一次只补缺项。会计科目是实际账簿，科目覆盖用于查缺项、停用项与未映射项。遇到例外，从规则包进入新建或调整，核对依据和适用条件，在账套规则版本批准后使用。法规目录、原文和旧账迁移对照独立查看。切换行业、准则或升级系统模板都不改写历史凭证。已有业务切换准则前先备份、预览并核对余额。

行业识别覆盖 13 类，其中金融、保险仅用通用明细，多行业冲突回通用。小企业 66 个一级科目按名称和类别归集，未知已记账科目阻止会小企及税务正式取数，先查科目覆盖和余额表，不要为通过检查重命名历史科目。小规模按季单一征收率测算只供核对，须复核实际计税销售额、专票、差额和附加资格。支持财政部推广版单上下文人民币 XBRL 原票 XML，不做验签验真。

### 证据关联与账税核对

智能收集上传后，勾选原件即可跨批次查找付款回单、报销单及采购验收单。先看“仅看例外”，再取消筛选并点击“处理全部可关联组”。无共同订单号的同额近日期付款只供核对预填。报销须有明确单号或反查票号及销方税号，且整单同额。验收须有订单、双方、金额、单号、日期、合格结论及结算依据。执行前复核原件和归属，只建待复核草稿或补报销附件。每次最多100组，账套超过5000份收集原件请手动归组。

企业准则账套打开财务报表即可查看并下载一般企业单体四表核对版和差异清单。适用财会〔2019〕6号附件2。请核实新金融、收入、租赁准则及列报版本，已执行财会〔2026〕11号者不适用。权益变动为简版，附注披露须另补。金融保险、合并及特殊行业格式未覆盖。

一般纳税人可在税务管理的“一般纳税人增值税核对”选择月份，对照税务平台填写四项税额和上期留抵，刷新查看差异和凭证行。留抵不抵减简易计税。未归集、预缴及账税差异阻止测算。只做临时核对，切月清空，不写申报。小型微利企业按季初末平均估算人数和资产，另核经营期、人员档案、派遣人数及优惠叠加。

### 岗位授权与年度汇算核对

在用户管理选关联员工，系统按已配置的部门、职务推荐角色。核对后点“追加建议角色”，也可直接选16套快捷岗位之一。保存时创建或复用本账套角色。权限叠加，可能查看其他员工单据，请核对授权范围。快捷岗位不含直录免审批、删除、备份或用户管理权限。已有角色可编辑，解除用户及预设引用后才可删除。修改共享角色影响所有使用者。账套角色删空后初始化会重建三种基础角色。

年度汇算先选年度，悬停或点击金额查看来源、公式和核验方法。可按明细或摘要检索已过账损益原单。明确的销售、管理费用明细预填招待费、广告宣传费及薪酬账载。请核对视同销售、扣除比例、实际支付、预缴及历史结转。薪酬扣除未确认时暂全额调增。零可能是待补数。手工覆盖包括零，按整行固定，恢复默认并保存后重新取数。先保存附表、重新测算、核对风险，再勾选确认导出。年度导出和生成待申报接口均须传入预览返回的 preview_token，测算结果变化须重新核对。Excel 是核对底稿，导出后由财务按当年官方表式复核，系统不向税务机关报送。

### 科目、组织与研发核验

从企业信息保存准则和主营行业后，在会计科目维护实际账簿。科目覆盖显示规则引用、可用明细及缺项；点击无匹配项可带入科目新建规则。迁移对照用于比较准则科目，系统规则包基线列出可用预设，账套版本保存企业自行调整的审批记录。通用明细涵盖收入、成本、薪酬、资产、研发与期间费用。空明细账套首次初始化时建立，已有账套在“预览并补齐行业明细”一次补齐。预设按唯一名称、类别及余额方向匹配账套实际编号，同名冲突可从覆盖页定位。

智能收集点击“上传附件并生成待复核草稿”，一次最多选择 100 份原件。可混合上传多笔业务，按组查看“复核草稿”“核对预填”和缺件提示。资料齐全的独立组先保存。缺票时直接补传，系统重新查找此前未归属的资料，也可选中后点“重新匹配并生成草稿”。同订单多票一次付款须合计相符；同一报销单的多张发票核对齐全后点“确认补到报销单”，保留审批状态。油费报销核对逐行金额、审批、收款人和付款凭证，代领需补授权。租赁须核对期间、标的及费用化规则。银行收费遇到汇总票、跨月或多笔同额时先查流水。已生成暂估草稿后再传回单，点“核对原凭证”核对原计提并补件。重复请求返回原草稿。历史重复件请核对原凭证。银行收费及活期结息按企业身份、流水、回单编号和交易日匹配，户别不明请补银行明细。符合条件的星号税额通信月结普票按账期暂估应付，不计进项税，请核对原期计提、员工垫付或银行付款。冲突或缺证据的组进入预填或核对，所有草稿均不自动过账。系统先查跨批次关联，再由购销身份、原件证据和本账套可用规则提供场景和金额。草稿优先采用已批准的账套规则，金额可从有效合计及明确税额推导。多解、冲突、红冲或归属待定时，页面提示待确认项目。模型建议和规则诊断收在展开项中。

部门与授权预设可从企业信息的人员与审批入口查看。方案默认勾选推荐岗位，管理员可一次套用或取消个别项。部门和职位名称可调整；人员任职与预设条件匹配后，用户管理展示可追加角色。v30 备份包含职位匹配限制与预设来源，旧账套空职位条件沿用原口径。

税务管理 → 应纳税报表 → 企业年度汇算 → A107012 研发加计。保存辅助账汇总行后，系统按年度合格支出测算第34、38行限额，核对费用化、资本化分配、账面研发费用、项目数、行业与加计比例。历史手填限额可恢复测算。核验表逐条列示结果、理由、复核步骤和原文页码，年度底稿列出差异。第51行最低为零，材料抵减超出部分结转第52行。立项、工时分配、受托方身份和专项企业资格仍需核实。


官方科目调整位于系统管理的财务规则模板“科目迁移对照”。点击“按企业准则调整官方编号”，可批量或逐项选择预览中的项目。预览依据企业已保存的执行准则，目标编码冲突须先核对。系统保留科目ID、凭证和明细关联，同步账套规则及模型反馈编码，保留明细原编号。报表和税务主取数按科目名称与类别归集，迁移仅接受相同归集含义的对应关系。操作日志保存编号名称前后值。更改企业准则不等于自动转换会计政策，迁移后仍应核对财务报表、税务表及智能收集样例。


智能收集新增“结算证据指南”，按行业查看25类常见业务材料和公开原文。费用分摊可按已核实权重试算，结果不直接过账。银行收费汇总票可关联同月同账号的全部回单，缺额直接补传。油费委托代领需报销审批人员核验授权原件，再重新匹配。单税种缴税与跨期已计提付款可根据明确序号或原计提凭证号生成核销草稿。部分付款、多税种、跨企业分割和有差额的往来仍需核对。


复杂结算在智能收集选中回单后展开“关联原凭证办理分次结算、退款或结转”，选择方式、原凭证号，必要时指定行号，再预览金额、已结、草稿占用和剩额，确认生成草稿。有明确原往来引用的原件可自动匹配。差额结算需同时选本期服务发票，前期差错须另核。预付结转请选择本期服务发票。系统核销关联不可单独删除，未过账草稿删除后释放占用。跨企业分割请选择原票、分割单和结算证据，经本账套人员核验后只记录本企业份额。混合缴税需完整列明税种、税期、金额和原计提号，滞纳金独立列支并预填年度汇算调增。

旧账同一往来明细已有未标明核销来源的反向记录时，先核对旧账及原凭证关系，系统不按原额继续付款。
