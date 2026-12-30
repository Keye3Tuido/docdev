# Changelog

## 0.4.0

- 产物体系：`docdev build` 现在同时保留 source SHA 清单、逐文件 AST、IR（DocIR）与编译单元、依赖/引用图、链接后的项目模型与展开文档包、验证报告、确定性构建日志、增量缓存索引与运行时清单；`product.json` 记录入口、全部清单 SHA、除自身外全部生成文件 SHA 与各阶段派生关系。
- 可执行产物：产物内提供 `serve.py` 与捆绑编译器；启动本地服务器、默认打开项目索引。`docdev serve` 同样可构建/加载产物并启动。
- 刷新同步：HTML 请求先校验产物 → 重新计算全部输入 SHA → 对变化的文档增量编译（复用未变文档的 AST/IR）→ 重新链接并重建图、文档包、报告、日志、缓存、索引与页面；删除文档不遗留陈旧页面。
- clean 回退：产物/缓存清单或内容摘要不匹配、编译器/配置/范围变化、增量阶段异常或显式 `--clean` 时丢弃缓存并全量重编。文档新增/删除本身不要求 clean。
- 源文件只读：构建与运行时同步只写产物目录；项目根输入文件、配置与资源不被修改。
- 索引页面固定为 `index.html`（`overview.html` 为别名），以高信息密度列出全部输入文件的 URI、类型、SHA-256、大小、IR/AST 入口、关系计数与诊断；`reading_entry` 改为索引中的“开始阅读”链接，不再替换索引页。
- 运行时容错：`docdev build` 仍在错误诊断时不写产物；`serve`/产物内服务器为展示最新状态允许带诊断更新，未解析引用显示为未解析文本，无效 `reading_entry` 记 `CFG001` 警告并回退为项目索引。
- 模块：新增 `ir/codec.py`、`adapters/product.py`、`adapters/incremental.py`、`adapters/serve.py`；CLI 新增 `serve` 子命令。
- 设计文档新增 [docs/artifacts.md](docs/artifacts.md)，并更新 README、架构和语法中的产物分层、运行时与只读边界。
- 项目采用 MIT License：新增 `LICENSE` 文件，在 `pyproject.toml` 声明许可与仓库 URL，并在 README 提供许可链接。

## 0.3.0

- 目录内受支持的纯文本文件（Markdown、JSON、YAML、纯文本）全部编译为离线站点页面；JSON/YAML 以保序数据树呈现，保留重复键、标量原文与类型，并另存整篇原文。
- JSON/YAML 解析失败时按 Raw 文本页面保留并记警告（DATA001/DATA002），不阻断导航生成；JSON 重复键记 DATA003 警告。
- 图片或普通链接指向的本地资源文件被识别、复制到 `resources/` 并重写页面链接与图片 src；外部资源不下载。缺失图片资源记 RES001；普通链接未命中文档和资源记 REF002。
- 资源引用单独解析，不进入文档边、反向引用、依赖图与孤儿判定；文档关系仍只由显式文档引用、关系角色与包含产生。
- 文本格式只有推荐约定：任意可读组织都可编译；组织越清晰，解析与规整越省力。构建产物的信息由文档内容、显式引用与资源决定，不依赖外部模板。
- 站点清单新增 `resources` 字段；搜索索引包含 JSON/YAML 数据与纯文本内容；YAML 前端依赖 `PyYAML>=6.0`。
- 架构与语法设计文档更新：记录格式建议原则、Data/Text 块、资源与文档关系分离；里程碑新增 M4。

## 0.2.0

- 构建产物从单文件 HTML 改为离线网站目录：每篇文档生成独立静态页面，样式、脚本、搜索索引与站点清单分离。
- 站点内部链接全部指向生成页面与生成锚点；包含内容在页面中展开，文档导航按规范文档标识组织。
- 构建目录整体替换，输出结果包含 `site.json` 站点清单与可复用的树摘要。
- 架构清理：命令行、驱动、配置、文件发现、源读取与诊断移入 adapters 层；main 只保留入口。
- 架构检查：补 CHANGELOG/版本元数据、把基础设施移出 main、移除 backends/normalize 中的类，可修复的 cleararch 告警（CMP-04、BND-04、backends/normalize 的 MET）已清零；剩余 `ir` 的 MET-03/04/05 是稳定具体数据模型的结构性度量结果，已记录在 ADR。
- `NormalizeResult` 移入 ir 模型；Markdown 前端补强 `strong`/`emphasis` 行内解析。

## 0.1.0

- M1–M3：文档发现、Markdown 无损前端、N001–N005 规整、DocIR、跨文档链接与项目模型。
- `docdev check` 与单文件 HTML 导航产物。