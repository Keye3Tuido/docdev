# DocDev

DocDev 是面向文档目录的编译器。它读取目录内受支持的纯文本文件（Markdown、JSON、YAML、纯文本）以及这些文档显式链接的本地资源，保留 AST、IR、关系图和构建缓存，并生成一套可执行的离线索引产物：高信息密度索引页面、本地服务器与逐文件整理内容。

当前版本 **0.4.0**。`docdev check` 零配置编译项目；`docdev build` 写出完整产物目录；`docdev serve` 或产物内的 `serve.py` 启动本地服务器，在页面刷新时按文件 SHA 增量同步。

- 产物与运行时设计：[docs/artifacts.md](docs/artifacts.md)
- 文档语法（v0 草案）：[docs/grammar.md](docs/grammar.md)
- 架构与完整规划：[docs/architecture.md](docs/architecture.md)
- 架构评审记录：[docs/adr/architecture-assessment.md](docs/adr/architecture-assessment.md)
- 变更记录：[CHANGELOG.md](CHANGELOG.md)

## 设计原则

1. **目录即项目。** 未指定入口或路径时，扫描项目下所有受支持的文档并全部编译；没有“被入口引用才编译”的裁剪。孤儿文档也会出现在索引中。
2. **文本格式只作推荐。** 只要源文本可读取并可解码，其信息就进入编译流程：能解析的结构化呈现，不能解析的保留原文。作者不需要模板、必需元数据或固定章节。文本组织得越清晰，解析和规整越省力，但这只影响构建成本，不决定信息能否被保留。显式引用、标识或包含关系无法唯一确定时仍是诊断错误。
3. **内容决定产物，信息与关系分开。** 站点呈现的信息来自被编译文档的实际内容、显式引用及这些引用指向的资源。文档之间的阅读、依赖和包含关系单独建模；资源引用不混作文档节点，也不猜测或改写来源。
4. **中间产物保留。** 无损 AST、IR（DocIR）、依赖/引用图、链接后的文档包、验证报告、构建日志和增量缓存保留在产物中。它们既用于审计，也用于在刷新时复用未变化文档、快速重建最终产物。
5. **最终交付物可执行。** 产物包含项目索引入口和产物内的 `serve.py`。启动后打开索引页面；每次刷新页面都会扫描源文件的增删与 SHA 变化，只重编译变化文档，必要时全量 clean。
6. **源文件只读。** 构建、同步与 clean 只在产物目录写入；原始文档、配置与资源不被修改。

## 工作方式

| 步骤 | 做什么 |
| --- | --- |
| 扫描 | 列出项目输入文件并计算 SHA-256；未指定范围时编译全部受支持文档，其它文件作为资源候选 |
| 解析 | 按格式读取源文件，保留原文、位置与无损 AST；JSON/YAML 保存顺序、类型与原文，纯文本逐字保留 |
| 编译 | 规整为 IR（DocIR）并执行符号与本地引用解析；生成 AST/IR 与缓存条目 |
| 链接 | 解析文档引用与资源；生成项目模型、关系图、链接文档包与可复用导航信息 |
| 验证与记录 | 输出验证报告；记录构建阶段日志与逐文件诊断 |
| 构建 | 写出索引页面、文档页面、资源副本、搜索索引与构建清单 |
| 运行 | 产物内服务器启动并打开索引；页面刷新时重新扫描并同步 |

## 试运行

```text
python -m pip install -e .
docdev check                    # 扫描项目并输出诊断
docdev check --json             # 机器可读结果（DocIR、项目模型、诊断）
docdev build                    # 生成 dist/site/ 完整产物（含中间产物）
docdev build --out out/site     # 指定产物目录
docdev serve                    # 启动本地服务器并打开项目索引
python dist/site/serve.py       # 直接运行产物内的服务器
python -m pytest -q             # 运行测试
```

退出码：`check`/`build` 为 0 表示没有阻断诊断，1 表示存在错误诊断，2 表示用法、配置或内部错误。`serve` 在本地持续运行，Ctrl+C 结束。

## 产物入口与本地服务器

- **人读索引入口**：`index.html`（`overview.html` 是同一索引的别名页）。`index.html` 始终是项目索引，不再是阅读入口文档页；配置的 `reading_entry` 以“开始阅读”链接出现在索引中。
- **机器总清单**：`product.json` 记录最终入口、每个产物清单的 SHA-256、除自身外全部生成文件的 SHA-256 与大小、运行时入口及 source → AST → IR → link → build → runtime 的派生关系。
- **可执行入口**：产物内的 `serve.py` 使用捆绑在 `artifacts/runtime/docdev/` 的编译器启动本地服务器；运行时需要 Python 3.12 及以上，YAML 文档仍需环境中可导入 `PyYAML`。
- **启动行为**：启动时先同步，打印本地 URL，默认打开 `index.html`；`--no-open` 关闭自动打开，`--port 0` 选择空闲端口，`--clean` 在启动时全量 clean。
- **默认监听地址**：`127.0.0.1`；服务器只读取产物目录与项目根中的文件，不访问网络。
- **读取项目根**：产物默认通过运行时清单中的相对路径找到项目根；产物单独移动到别处时用 `--root DIR` 指定。使用外部配置文件时还需 `--config FILE`。
- **运行时状态**：`/__docdev/status` 返回最近一次同步的模式、编译/移除文件列表、文档数、诊断数、clean 原因与错误；HTML 页面顶栏显示对应状态。
- **刷新触发同步**：每个 HTML 页面请求（包括刷新）在返回页面前先同步；CSS、JS、图片等子资源不触发同步。响应使用 `Cache-Control: no-store`。

### 刷新时的增量与 clean

每次同步先校验产物总清单与中间产物清单的摘要，然后重新计算**全部输入文件**的 SHA-256 并与保留的 source 清单比较：

1. 没有文件增删或 SHA 变化：不重编译，返回 `up_to_date`。
2. 有变化：复用 SHA 未变文档的 AST/IR，只重新解析、编译 SHA 变化或新增的文档；删除文档从当前集合中移除。然后重新链接、重建关系图/链接文档包/报告/日志/索引/页面并清理陈旧文件。
3. 产物清单或缓存不一致、编译器/配置/范围变化、增量阶段异常：丢弃缓存并**全量 clean**；全部文档重新编译，全部产物重新生成。

文档新增或删除本身不要求 clean：source 文件集合直接改变，删除的文档不会留在当前编译集合中；链接与构建每次都按当前集合重算，旧页面与旧中间产物会被移除。clean 针对的是增量状态不可信或不兼容，而不是正常的新增、删除。

编译阶段按文档增量，**链接与构建阶段对当前项目全量重算**。这保证反向引用、孤儿、图、导航与页面总是彼此一致，也避免按文件删除/改名时留下陈旧关系。

### 源文件只读与错误策略

- `build`、`serve`、增量同步与 clean 只写产物目录；项目根内的源文件、配置与资源只被读取。产物目录若位于项目根内，扫描时会排除它。
- `docdev build` 存在错误诊断时不写产物，保留旧产物；`docdev serve`/产物内服务器为了展示最新状态，允许在诊断错误存在时更新产物：未解析引用仍显示为未解析文本，索引显示错误，无法解码的文档跳过并保留诊断。
- 运行时 `reading_entry` 指向的文档不存在时，索引仍可生成，记 `CFG001` 警告并回退为项目索引入口。

## 当前实现（0.4.0）

- **发现**：递归扫描 `.md`、`.markdown`、`.json`、`.yaml`、`.yml`、`.txt`；未指定路径时全部文档都是根。所有未忽略文件都进入 source 指纹清单；只有文档与显式引用的资源进入整理内容和页面。
- **前端与 AST**：Markdown 保留原文、位置与无损 AST；JSON 保留键顺序、重复键、标量类型与原文；YAML 保留标签类型与多文档；纯文本逐字保留。AST 作为独立中间产物逐文件保留。
- **规整与 IR**：N001–N005 规整规则执行并记录编辑；编译单元保留 IR（DocIR）、符号、引用和编译期诊断。无效 JSON/YAML 降级 Raw 并记警告（`DATA001`/`DATA002`），JSON 重复键记 `DATA003`。
- **中间产物**：保留 source SHA 清单、AST、IR/编译单元、缓存索引、依赖/引用图、链接后的项目模型与文档包、验证报告、构建日志与运行时清单。
- **链接与资源**：普通链接先解析文档，未命中本地文档但命中非文档文件时解析为资源；图片只解析资源。资源复制到 `resources/` 并改写页面链接与 `src`；资源不生成文档边，不参与反向引用、依赖图或孤儿判定。
- **构建产物**：项目索引、文档页面、资源副本、样式、搜索索引、构建清单、中间产物、运行时与总清单写入同一产物目录（默认 `dist/site/`）。
- **索引页面**：项目索引列出全部输入文件的 URI、类型、SHA-256、大小、整理内容（IR）与 AST 链接、文档关系计数、资源引用计数和诊断统计；文档页面、搜索、反向引用、大纲与导航保持可用。
- **运行时**：产物内服务器在 HTML 请求前同步，提供 `/__docdev/status`；索引页面显示最近同步状态；刷新后看到最新页面。
- **确定性**：同一输入、配置与输出位置重复执行 `docdev build` 得到相同文件集合、逐字节内容与树摘要。片段解析、JSON/YAML 输出与清单排序稳定；产物不写时间戳（运行时同步状态只在响应中）。
- **诊断**：保留原有 `REF`、`ID`、`INC`、`SRC`、`DATA`、`PARSE`、`LINK`、`RES` 系列诊断；运行时的无效阅读入口记 `CFG001` 警告。
- **架构分层**：`main` 只保留入口；`adapters/` 含 CLI、驱动、配置、发现、源读取、产物生成、增量引擎与本地服务器；`backends/site.py` 负责页面渲染；`frontends/` 负责格式；`normalize/`、`semantics/`、`linker/` 是用例层；`ir/` 是共享模型与编解码。

### 当前边界

- 编译范围仍是受支持文本文件与显式引用的本地资源；未被引用的其它文件只有 SHA 清单项，不进入整理内容或页面。
- 只识别 Markdown 中的显式链接与图片为资源引用；JSON/YAML 的字符串值即使看起来像路径，也不会被猜测为资源。
- 编译按文档增量，链接、图与页面构建仍是全量重算；尚未实现页面级增量渲染。
- 运行时状态是最近一次同步结果，不保存无限历史同步日志；确定性构建日志保存在 `artifacts/reports/build-log.json`。
- Markdown 列表、表格与引用中的行内内容仍由文本片段再次解析；块级锚点与术语符号尚未建模。

## 产物目录（默认 dist/site）

```text
index.html                         项目索引（最终人读入口）
overview.html                      项目索引的别名页
pages/**.html                      每篇文档的页面
resources/**                       被显式引用的资源副本
assets/                            style.css、app.js、search-index.js
serve.py                           产物内本地服务器入口
product.json                       产物总清单：入口、各文件 SHA、运行时、派生关系
site.json                          构建清单：页面、边、孤儿、资源、导航
artifacts/source/manifest.json     全部输入文件 SHA-256、大小、状态与内容入口
artifacts/ast/manifest.json        无损 AST 清单与逐文件 AST 文件
artifacts/compile/manifest.json    IR（DocIR）与逐文件编译单元
artifacts/cache/manifest.json      增量缓存索引与失效规则
artifacts/graph/graph.json         节点、阅读/依赖/包含边、引用与资源引用图
artifacts/link/project.json        链接后的项目模型与导航
artifacts/link/bundle.json         链接并展开后的文档包
artifacts/reports/validation.json  验证报告与逐文件诊断统计
artifacts/reports/build-log.json   确定性构建阶段日志
artifacts/runtime/manifest.json    运行时清单与启动配置
artifacts/runtime/docdev/          产物内捆绑的编译器包
```

各中间产物之间的准确输入、输出与消费者关系见 [docs/artifacts.md](docs/artifacts.md)。页面内的文档链接只指向生成页面和生成锚点，不指向源文件；资源链接指向 `resources/` 副本。

## 命令

```text
docdev check [PATH...]       发现、编译、链接、验证并输出诊断
docdev build [PATH...]       写出完整产物（含中间产物与运行时）
docdev serve [PATH...]       启动本地服务器并在页面刷新时同步
docdev query "SQL"           在机器编码上临时查询（后续）
docdev run POLICY.sql        查询或策略（后续）
docdev repl                  交互式只读查询（后续）
```

`check`/`build` 支持 `--root DIR`、`--config FILE`、`--json`、`--quiet`；`build` 支持 `--out DIR`。`serve` 支持 `--root`、`--config`、`--out`、`--host`、`--port`、`--no-open`、`--clean`、`--quiet`。`build --json` 输出汇总、诊断与产物信息（目录路径、文件数、总字节数、树摘要 SHA-256）。

## 配置

项目根的 `docdev.toml` 可省略。

```toml
[discovery]
include = ["docs/**", "README.md"]
exclude = ["docs/drafts/**"]

[output]
path = "dist/site"              # 产物目录，相对项目根；--out 可覆盖
reading_entry = "README.md"     # 可选；在项目索引中提供“开始阅读”链接
```

模式按项目相对路径匹配：`**` 跨目录，`*` 不跨目录；省略 `include` 时扫描全部受支持文档。`include`/`exclude` 只筛选文档；资源按显式引用解析，source 指纹清单仍覆盖忽略目录之外的全部输入文件。`path` 与 `--out` 指向已存在的文件、项目根、项目根的父目录或包含源文档的目录时按配置错误处理。未知配置节或键按配置错误处理，退出码 2。

## 依赖与目录结构

运行环境为 Python 3.12 及以上；YAML 前端依赖 `PyYAML>=6.0`。产物内捆包编译器源码，因此运行产物中的 `serve.py` 不要求预先安装 `docdev` 包；Python 与 YAML 依赖仍需可用。

```text
doc-compiler/
  LICENSE
  pyproject.toml
  docdev.toml
  CHANGELOG.md
  README.md
  docs/
    architecture.md
    grammar.md
    artifacts.md
  src/docdev/
    __init__.py, __main__.py
    adapters/     cli.py、driver.py、config.py、discovery.py、source.py、diagnostics.py、product.py、incremental.py、serve.py
    frontends/    __init__.py、base.py、markdown.py、data_json.py、data_yaml.py、plaintext.py
    normalize/    rules.py
    ir/           model.py、codec.py
    semantics/    symbols.py、resolve.py
    linker/       linker.py、expand.py
    backends/     site.py
  tests/
    test_*.py
```

## 当前进度

- [x] 架构规划与文档语法 v0 草案
- [x] M1 发现、Markdown 前端与规整
- [x] M2 跨文档链接与项目模型
- [x] M3 离线站点（0.2.0 起为网站目录）
- [x] M4 全目录文本与资源（0.3.0）
- [x] 0.4.0 产物体系与运行时：中间产物保留、可执行服务器、刷新增量同步与 clean 回退
- [ ] 后续：解释器与查询、更多格式、增量链接/页面渲染优化、DocIR 结构补全

## License

[MIT](LICENSE)
