# DocDev 产物与运行时

DocDev 把一次编译拆成可保留的中间层和一个最终可执行产物。最终产物用于人阅读和本地服务；中间产物用于说明信息如何得到，并在刷新时复用未变化的部分。所有原始文件只读。

## 1. 两层交付

| 层 | 内容 | 用途 |
| --- | --- | --- |
| 中间产物 | source SHA 清单、AST、IR/编译单元、缓存索引、关系图、链接模型、链接文档包、验证报告、构建日志 | 检查编译依据；支持增量编译和重新链接 |
| 最终可执行产物 | 项目索引、文档页面、资源副本、样式、搜索、`site.json`、`product.json`、`serve.py`、捆绑编译器 | 直接打开索引；启动本地服务器并在刷新时同步 |

产物总目录默认是 `dist/site/`。`product.json` 是总清单，记录入口、所有清单级产物的 SHA-256、除自身以外每个生成文件的 SHA-256 与大小，以及各阶段的输入和输出。

## 2. 产物关系

```text
原始输入文件（只读）
      │  发现 + 逐文件 SHA-256
      ▼
source/manifest.json ────────────────┐
      │                              │
      ├──解析──▶ ast/                 │
      │            │                 │
      │            ▼                 │
      └──规整──▶ compile/（IR）       │
                    │                 │
                    ├──链接──▶ link/project.json
                    │           link/bundle.json（展开后的文档包）
                    │           graph/graph.json（依赖/引用图）
                    ├──验证──▶ reports/validation.json
                    │           reports/build-log.json
                    └──构建──▶ pages/、index.html、site.json

ast/ + compile/ + source SHA ──缓存索引──▶ cache/manifest.json
上述全部 + 站点 + 捆绑编译器 ──打包──▶ product.json + serve.py
```

`cache/manifest.json` 只索引已经保留的 AST 与 IR，不复制它们。运行时装载缓存后，依据源文件 SHA、编译器指纹、配置摘要和产物摘要判断能否复用。

## 3. 逐文件产物

### 3.1 source

`artifacts/source/manifest.json` 为每个扫描到的输入文件保存：

| 字段 | 说明 |
| --- | --- |
| `uri` | 项目相对 POSIX 路径 |
| `sha256` | 当前文件字节的 SHA-256；文件不可读时为 `null` 并带 `error` |
| `size` | 字节数 |
| `kind` | `document` 或 `resource` |
| `format` | 文档格式，或资源的扩展名 |
| `status` | 文档：`compiled`、`unreadable`、`excluded`；资源：`referenced`、`unreferenced` |
| `compilePath`、`astPath` | 编译成功文档的 IR 与 AST 文件 |
| `buildPath` | 被引用资源在站点内的副本路径 |

`include`/`exclude` 和路径范围只筛选文档；文件是否放进去重清单由发现规则和忽略目录决定。被 `include`/`exclude` 排除的文档仍保留 SHA，`status=excluded`。未被引用的资源只保留 SHA 与状态，不复制内容。

### 3.2 ast

`artifacts/ast/manifest.json` 列出每个编译文档的 AST 文件、源 SHA 与 AST 文件 SHA。每个 AST 文件是 `docdev.ast-unit`，保留完整的无损解析节点树与原文。JSON/YAML 的 AST 保留其格式节点树；纯文本保留文本节点。

### 3.3 compile / IR

`artifacts/compile/manifest.json` 列出每个编译单元的源 URI、SHA、格式、标题、章节数、IR 文件路径与内容 SHA。`artifacts/compile/files/*.json` 中的 `docdev.compile-unit` 包含：

- 指向同文档 AST 的路径与摘要；
- 规整后的 IR（`DocIR`：标题、元数据、章节、块、编辑记录、来源）；
- 符号、引用候选与编译期诊断；
- 编译器指纹。

### 3.4 cache

`artifacts/cache/manifest.json` 是持久编译缓存的索引，逐条记录源 SHA、IR 文件与 SHA、AST 文件与 SHA、`cacheKey`，并声明失效条件：

- 编译器指纹、配置摘要或源文件 SHA 变化；
- 文件新增、删除导致集合变化；
- 缓存或产物清单损坏、版本不兼容，或增量阶段出现异常。

当前实现默认保留全部中间产物；加载产物时可以只看所需层，例如只读取 AST/IR 来重建链接，不必重新解析源文件。尚未提供按产物类型裁剪保留内容的开关。

### 3.5 link、graph、bundle

- `artifacts/link/project.json`：链接后的文档目录、符号、文档边、引用、资源引用与导航。文档条目包含页面路径、IR/AST 路径和 SHA。
- `artifacts/graph/graph.json`：节点、全部文档边、阅读边、依赖边、包含边、资源引用与未解析引用；数据源是链接后的项目模型。
- `artifacts/link/bundle.json`：每篇文档链接并展开后的内容包、页面与导航；包含展开结果保留来源 URI 和包含位置。

资源引用不成为文档边或文档节点；图与链接模型分别记录它们，页面上的资源仍指向 `resources/` 副本。

### 3.6 report、log

- `artifacts/reports/validation.json`：验证状态、总汇总、索引汇总、逐文件诊断计数与完整诊断列表，含代码、级别、位置与消息。
- `artifacts/reports/build-log.json`：确定性的阶段日志，列出各阶段输出和 SHA-256，不写时间戳。运行时在内存中保留最近一次同步报告并通过 `/__docdev/status` 返回；不追加无限历史同步日志。

### 3.7 build 与最终入口

`site.json` 是构建产物清单，记录页面、文档大纲、边、孤儿、资源、导航、索引汇总和产物路径。`index.html` 是**项目索引**，`overview.html` 是同一索引的别名页。`reading_entry` 只决定索引中的“开始阅读”链接目标，不再替换 `index.html`。

索引逐行展示全部输入文件：URI、类型、SHA-256、大小、文档关系计数、IR/AST 链接、资源引用计数和诊断统计。页面、搜索与导航由当前链接模型生成。

## 4. 运行时

### 4.1 启动

```text
python dist/site/serve.py              # 启动产物内服务器并打开项目索引
docdev serve                           # 用当前安装的 DocDev 构建/加载并启动
docdev serve --out out/site --port 0 --no-open
```

产物内的 `serve.py` 把 `artifacts/runtime/docdev/` 放在导入路径前面，因此不依赖预先安装的 `docdev` 包。它仍需要 Python 3.12+，YAML 文档需要可用的 `PyYAML`。

启动时读取运行时清单中的项目根、配置与编译范围；`--root`、`--config` 可覆盖。源文件或被引用资源只读；写入只发生在产物目录。默认监听 `127.0.0.1`，自动打开浏览器；`--no-open` 可关闭。

### 4.2 刷新同步

每个 HTML 请求（包括刷新 `index.html` 或任意页面）都会先同步，然后才返回文件。CSS、JS、图片等子资源请求不触发同步。响应使用 `Cache-Control: no-store`，防止浏览器用旧索引跳过刷新。

一次同步的步骤：

1. **校验产物**：核对 `product.json` 与各清单的 SHA-256；启动时还校验 AST/IR 文件与其清单一致。
2. **扫描输入**：重新发现文档与资源候选，并重新计算每个输入文件的 SHA-256。
3. **无变化**：文件集合与 SHA 和上次 source 清单完全相同，返回 `up_to_date`，不重写产物。
4. **增量编译**：对 SHA 变化或新增的文档重新解析/编译；SHA 未变文档复用保留的 AST 和 IR；已删除文档从当前集合移除。
5. **完整链接与构建**：按当前文档集合重新链接，重建 `link`、`bundle`、`graph`、`cache`、报告、日志、索引、页面、资源副本与清单。页面级渲染尚未做增量。
6. **清理**：产物目录中不属于本次生成集合的文件被删除；按文件原子替换。

因此，**文档新增或删除本身不要求 clean**。删除文档不会留下页面、编译单元或关系节点，因为当前集合由每次扫描重新确定，链接与构建也每次全量重算。

### 4.3 clean 回退

以下情况丢弃编译缓存，全部文档重新编译并重新生成全部产物：

- 启动时产物文件不存在，或缺 `product.json`、AST、IR、清单，或内容与摘要不符；
- 刷新时产物清单或中间产物清单出现摘要不匹配；
- 编译器指纹、IR schema、配置摘要或编译范围变化；
- 增量阶段抛出异常或产生不一致状态；
- 显式指定 `--clean`（`docdev serve --clean` 或 `python dist/site/serve.py --clean`）。

clean 不改写源文件，只重建产物目录内容。

### 4.4 错误与最新页面

- `docdev build` 遇到错误诊断时不写产物，保留旧产物。
- 产物内服务器和 `docdev serve` 为了展示最新状态，允许带诊断错误重建：未解析引用仍以未解析文本显示，错误进入索引和验证报告；无法读取或解码的文档被跳过并带 `SRC` 诊断。
- 运行时 `reading_entry` 无法解析时，索引仍生成；记 `CFG001` 警告且不设置阅读入口链接。

### 4.5 状态

`GET /__docdev/status` 返回最近一次同步结果：

```json
{
  "ok": true,
  "mode": "incremental",
  "compiled": ["docs/guide.md"],
  "removed": [],
  "documents": 5,
  "sourceFiles": 12,
  "errors": 0,
  "warnings": 0,
  "notes": 0,
  "cleanReason": null,
  "error": null,
  "productSha256": "…",
  "productFiles": 63,
  "entry": "index.html"
}
```

`mode` 为 `up_to_date`、`incremental`、`clean` 或 `failed`。页面顶栏会显示该状态。

## 5. 保证与边界

- **只读源**：构建与运行时只调用读取接口访问项目输入；写入范围是产物目录。产物目录位于项目根时，扫描排除该目录，避免把产物当输入。
- **入口唯一**：人读入口 `index.html`；机器总清单 `product.json`；运行入口 `serve.py`。
- **哈希覆盖**：所有输入文件和每个中间产物清单都有 SHA-256 记录；IR/AST 文件各自有内容 SHA；`product.json` 的 `files` 逐个记录除自身之外的全部生成文件（页面、样式、脚本、资源副本、中间产物、运行时文件与清单元数据）的 SHA-256 与大小。`product.json` 自身由构建结果中的树摘要覆盖。
- **默认全保留**：当前版本默认保留全部中间产物，便于审计与增量复用；未提供按产物类型裁剪的配置。
- **并发**：本地服务器用一把重入锁串行化同步与读取，避免刷新和子资源请求读到混合版本。
