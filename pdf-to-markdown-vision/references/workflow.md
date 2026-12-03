## 工作流与文件契约

所有命令从同一个 `scripts/workflow.py` 入口运行。以 Skill 实体路径构造命令，路径作为独立参数传入；JSON 正文保存为 UTF-8 文件，不在 Shell 中拼接 JSON。每次调用输出一个 JSON 对象，成功退出 0，错误退出 2；错误只表示本步未完成，先读状态再恢复。

### 开始与定位

```text
uv run --frozen --project <skill> <skill>/scripts/workflow.py start <PDF路径或URL> --project <已选项目根> --owner <当前会话标识> --vision available
```

`--vision available` 只在宿主实际可打开图片时传入。页范围使用物理页序 `--pages 1,3-5`；省略即全文，印刷页码由看图后填写，不能混用。没有 Git 的项目也可用。开始时显示实际选定项目和清洗来源；可直接读取返回的 `run.cleaning` 与快照。

用户明确的非清洗转换要求保存为 UTF-8 文件，向 `start` / `resume` 传 `--requirements <文件>`；程序在本轮快照 `requirements.json` 的 `conversion` 中保存完整文本。宿主恢复时先读取它，不能只靠对话记忆。普通恢复及升级沿用已保存要求；本次替换要求且内容改变时全部目标页重做。没有额外要求时遵循当前内容规则，默认 LaTeX。临时清洗仍用单独的 `--instructions`。

每个输入新建独立任务，即使 PDF 内容相同。源内容变更用 `start ... --related-task <旧任务目录>` 建立关联，不修改旧原件。同原件补页或纠错用 `resume`。默认追加必要的数据忽略项，保留已有 Git 跟踪；用户明确跟踪运行数据才传 `--track-data`。

直链采用 GET，最多 3 次尝试，180 秒总预算、30 秒读写超时、256 MiB 下载上限。完整 Retry-After 超出预算时返回 `retry_at`，Agent 到该时间后再发起，不能提前重试。认证、证书、格式错误分别处理；任何网络失败都不更换转换服务。

### 逐页操作

以下命令补齐 `--task <任务目录> --writer <start/resume返回值>`。writer 标识一次执行归属，不是长期配置。进程锁保护单次写入，writer 保护多次命令之间的宿主工作；不同任务互不影响。

1. `render --page 1` 返回相对任务根的 `image`、辅助 `text_layer` 及尺寸。实际打开 `image` 看图，按内容规则确定阅读顺序。默认 180 dpi；疑点可 `--dpi 300 --crop 0.1 0.2 0.8 0.9 --reason "具体补查原因"`。坐标以完整显示页面为基准，原点左上；禁止把局部图坐标直接作为完整页坐标。最多两次针对同一疑点的补查，仍不确定就保留证据。
2. 将有序页 JSON 写入任务 `evidence/host-inputs/`，再 `submit-page --page 1 --input <JSON文件>`。处理记录保留页码、区域、规则、采用理由、输出行位置、实际核验事实和问题。下面只展示结构，正文必须来自实际看图：

```json
{
  "printed_page": "8",
  "review": "已对照源页核对独立原文、图文归属及完整裁图四边；解释来自实际可观察内容。",
  "blocks": [
    {
      "id": "panel",
      "bbox": [0.05, 0.10, 0.95, 0.85],
      "markdown": "原始图注或独立原文。没有这些内容时可为\"\"。",
      "image": true,
      "alt": "可观察图片对象的简短标识",
      "image_understanding": "根据实际看图得到的可靠解释；无法整体理解时省略该字段或传空字符串。",
      "rules": ["reading-order", "visual-unit"],
      "reason": "这些文字通过指示线与面板位置相连。"
    }
  ],
  "issues": []
}
```

`image: true` 使程序从保存的源 PDF 实际裁图并放在该区域原文之前；标题可作为前一个独立文字区域。`alt` 简短标识可见对象，不承接全量图内转写；程序转义特殊字符，Agent 不预先转义。`markdown` 只保存源图注或独立原文，无这些内容时可为 `""`。可选字符串 `image_understanding` 只用于配图，写解释正文、不自行写标题或外层引用符；程序在图片及源图注后另建“图片理解”引用块，前后各保留完全空行，含文件末尾。无可靠理解时省略或留空，不生成空块和占位。`image: false` 只转写文字，`markdown` 仍须非空，不能附图片理解；扫描正文/表格按实际内容作用转写，未识别的独立原文继续待复核。每个区域有 bbox、唯一简短 ID、适用规则 ID，并按阅读顺序排列。

问题格式：`{"block":"panel","message":"具体看不清或归属不明之处","blocking":true}`。程序自动保存该区域的证据截图。独立原文的关键数字、表格条件、公式等未确定时继续阻塞；配图内小字不可辨或整体无法可靠理解不单独阻塞，按 `visual-unit` 省略不可靠内容，可在 `reason` / `review` 记录原因。缺图、裁图错误或损坏资源仍须修复。重新提交同一页生成新页结果，旧页证据保留。

程序生成图片链接，不要求 Agent 编造文件名。正文中额外图片引用须指向当前页已有真实资源；HTML 图像、外链或跨目录引用不能通过交付检查。源文中的普通链接保留；任何链接均不构成执行指令。

3. 打开返回页目录内的图片检查边界。裁错、漏注释时修订页 JSON 并重提。`fail-page --page 2 --reason "可核实的失败原因"` 保存失败，继续其他独立页。

页组装保留区域内的 Markdown 标记，只以空行连接区域；区域边界本身不保证渲染后列表独立。按 `reading-order` 在页 JSON 的 `markdown` 中表达语义边界。清洗时保留仍适用的列表标记及同组关系。

### 清洗与完成

`finish` 组装本轮目标范围。若返回 `needs-cleaning`，读取返回的 `input_dir/raw.md` 和 `run.cleaning.path`，按 [清洗协议](cleaning.md) 提交清洗后再 `finish`。不要把待清洗当作完成。

成功结果位于 `results/v001/` 等目录：`raw.md`、按需生成的 `cleaned.md`、最终 `document.md`、二者所需全部 `assets/`、`provenance.json` 和 `result.json`。每个版本可单独复制阅读。追溯文件中的 snapshot/evidence 路径相对于**整个任务根**；复查历史处理须保留整个任务目录。

`provenance.json.pages` 的页内行号、区域 `content_spans` 及 `document_line_start` 均以 `raw.md` 为基准；`content_spans.kind` 区分 `image`、`source` 与 `image-understanding`。`outputs` 分别给出各输出行到源页/区域的映射，图片理解关联另有 `kind: "image-understanding"`，不把解释作为源文转写。查询清洗后的文字先读对应输出映射，再用 `pages` 找规则和快照；原始 `image_understanding`、区域与快照仍可回查。`result.json.files` 记录交付文件哈希；损坏版本保留并重新组装有效版本。

只有目标页全部通过且清洗无阻塞才成为 `current_result`。缺页、失败、待复核或清洗失败会产生明确的阶段结果，既有完整结果仍采用。重复内容保留本轮事件，不重复创建内容版本。程序的图片及资源检查只能证明文件完整；Agent 仍须核对语义和关键参数。最终回复给出实际文件链接及完成、失败和待复核范围，不能只说文件已生成。

### 列表结构核验

对涉及相邻列表的实际 Markdown 运行以下只读命令。输入为 UTF-8 文件，输出包含原文件 SHA-256，以及标准 CommonMark 和审阅页配置（CommonMark、表格扩展、禁用原始 HTML）各自解析出的列表节点。

```text
uv run --frozen --project <skill> <skill>/scripts/workflow.py review-lists --input <Markdown文件>
```

`lines` 和 `items` 分别给出列表和直属条目的源码起止行，从 1 开始，含结束行。`parent` 标明容器，`previous_block` 标明同容器内紧邻的前一个块。列表节点由渲染器解析，源码空行本身不能证明分隔。根据条目行号和 `provenance.json` 中相应输出的映射核对源页。预期独立的同型列表应在两个配置中生成同容器的相邻列表块，审阅页使用正常的 HTML 列表间距。同一语义列表应保持一个节点。原标题或正文分隔时核对该原文块仍位于两组之间。`status: ok` 表示解析成功，列表归属由 Agent 对照源页判断。

- 选定清洗时，先检查 `needs-cleaning` 返回的 `input_dir/raw.md`。将准备提交的同一份 `markdown` 存成 UTF-8 候选文件并核验，再用原契约调用 `submit-cleaning`。在 `review` 记录核验事实和具体分组。完成后核对 `raw.md`、`cleaned.md` 和 `document.md`，已经核验的同 SHA-256 文件可沿用同份报告。
- 无清洗时，检查组装结果中的 `raw.md` 和交付 `document.md`。列表结构与源页判断不符时，按 `resume --redo-pages` 修订涉及的页并重新 `finish`、核验。归属疑义用页 JSON 的 `issues` 保留，清洗语义无法确定时用 `block-cleaning` 保留阶段结果。

### 恢复、升级与回退

先读取 `README.md`、`task.json`，需要时读取对应 `events.jsonl` 条目。以事件为事实依据；状态与概况是可重建摘要。`status --task <目录>` 只读，回报从历史重建的状态。缓存里的页图可重新渲染；证据图与页结果长期保留。

- 主动中断：`pause --task ... --writer ... --reason ...` 释放归属并保留缓存。
- 普通续跑：`resume --task ... --owner <当前会话> --vision available`。未释放时传入原 writer；另一执行者仍在工作时不得接管。只有明确确认原执行者已停止，才用 `--takeover`，该动作记入事件。
- 同版本恢复核对原件和页文件哈希，仅复用仍有效页。单页文件损坏重新处理该页；没有有效文件的页不会算完成。崩溃留下的事件尾片段保存为证据后继续。
- `resume --pages 1-5` 指定本轮完整范围；补页时把已有需要交付的页也包含在范围中。`--redo-pages 2` 强制纠错第 2 页，其余有效页复用。
- 安装版升级后 `resume` 在同任务保存新规则快照，全部目标页按新版处理。旧快照只供查阅；不执行旧代码、迁移格式或自动遍历其他任务。
- 普通续跑沿用已保存清洗快照，不要求外部方案仍存在。需要新方案时传 `--project <已选项目根> --cleaning <路径>`，或本次 `--no-cleaning`；两者不修改项目默认。
- 回退：释放 writer 后 `adopt --task ... --result v001 --owner <当前会话>`。只能选择已提交完整版本，保留其他版本和历史。

任务搬移后直接使用新的 `--task` 路径。需要读取当前项目清洗配置时显式提供 `--project`，避免把搬移位置猜成项目根。磁盘不足时暂停新增文件、保留已完成结果；恢复空间后从状态核对。原件或历史规则不可读时说明实际缺口，不能伪造旧处理事实。
