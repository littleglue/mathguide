# AI 数学助手（MathGuide）

一个面向**专业数学学习**的 Windows 桌面助手（单文件 exe）：

1. **先思路，后解答**：提问后第一轮只给「题型与考点 → 启发式问题 → 方法路线 → 常见陷阱」，不会直接甩答案；追问「继续 / 完整解答」后才给出分步推导、依据与易错点，还能一键要「拓展知识」与「举一反三」练习。
2. **本地资料库**：导入教材/讲义（PDF、EPUB、DOCX、TXT、Markdown），自动解析、切块、建全文索引；每次提问先检索你的书，回答里用 `[1] [2]` 标注书名与页码，右侧面板可双击查看原文。扫描版 PDF 会用 OCR 自动识别（含公式，输出 LaTeX）。
3. **个人题库（本地数据库）**：对话自动入库，并自动标注「一级分类 / 题型 / 难度 / 核心方法 / 标签」；可搜索、筛选、收藏、标记掌握度（未掌握/复习中/已掌握），随时让助手重讲或出同型题，支持导出 JSON / Markdown。

所有数据都在本机（SQLite + JSON），API Key 只保存在你自己的配置里，**不会内置到 exe**。

---

## 快速开始

1. 把整个 `AI数学助手` 文件夹放到**普通目录**（如 `D:\Tools\` 或桌面），不要放在受系统策略限制的目录（例如某些被安全软件锁定的工程目录），双击 `AI数学助手.exe`。
2. 首次启动会引导填写 API Key。到 [platform.deepseek.com](https://platform.deepseek.com) → API Keys 创建 Key，粘贴进来 → 「测试连接」→「保存并开始」。
3. 「做数学」页输入题目（可以直接写文字，数学式用 `$...$` / `$$...$$` 写 LaTeX，也可以写 `∫₀¹ x² dx` 这种 Unicode）→ `Ctrl+Enter` 发送。
4. 需要完整解答时回复「继续」，或点快捷追问按钮。

> 自检：`AI数学助手.exe --selftest` 会在 `%TEMP%\mathguide-selftest.txt` 写入运行环境检查（存储、PDF、公式渲染、DOCX）；
> `--imagecheck [图片路径]` 检查图片→OCR→识图模型整条链路；`--checkdelete` 检查会话删除逻辑；`--updatecheck [清单地址]` 检查更新通道（结果都在 `%TEMP%\mathguide-*.txt`）。

### 三种典型用法

| 你想做什么 | 操作 |
| --- | --- |
| 学习一道新题 | 直接问题目 → 看思路 → 自己尝试 →「完整解答」对照 →「举一反三」练习 |
| 拍/截图的题 | 截图后 `Ctrl+V` 粘贴，或把图片拖进窗口 → 直接发送（可只发图片） |
| 让助手按你的教材讲 | 「资料库」导入 PDF → 等待索引完成 → 回到对话问题目（书里相关章节会自动被引用） |
| 整理错题本 | 回答下方点「存入题库」或依赖自动入库 → 「题库」页补全题型/错因 → 按掌握度筛选复习 |

---

## 功能细节

### 1. 对话与教学模式
- 模式下拉框：**先给思路 / 完整解答 / 拓展知识 / 举一反三 / 自由问答**；默认按「先给思路」。
- 追问自动升级：上一轮是思路时，直接回复「继续」「why」「第 2 步怎么来的」会自动切到完整解答。
- **图片与文件上传**：点「＋ 图片/文件」、`Ctrl+V` 粘贴截图、或把图片/题目文件**直接拖进窗口**。图片会先做 OCR（识别出 LaTeX 文本），再连同原图交给识图模型（默认 `deepseek-flash`）；支持 PNG/JPG/WebP/BMP/GIF/TIFF，超过 1600px 自动缩放；一次最多 6 张。TXT/MD/TEX 等文本文件拖入后内容直接进入输入框。
- 回答以 Markdown + LaTeX 生成，界面把公式渲染成 Unicode 显示（`∫₀¹ x² dx`、`a/b`、矩阵、分段函数等），同时「复制回答」保留原始 LaTeX。
- 「停止」可以中止正在生成的请求；流式输出边生成边显示。
- 会话列表：**删除选中**只删选中的那条，并自动清理遗留的空对话；「清空」删除全部历史；重命名在右键菜单。上次打开的对话会在下次启动时自动恢复。

### 2. 资料库（RAG）
- 支持 **PDF / EPUB / DOCX / TXT / Markdown**，可多选导入、拖拽导入。
- PDF：有文字层直接抽取；扫描页自动判定并调用 OCR（识别公式并输出 LaTeX），重复页眉页脚自动去除。
- 切块：按标题与段落边界切分为小知识块（默认 600 字、重叠 100 字），每个块记录书名、页码、所属小节。
- 检索：SQLite FTS5（trigram，中文子串可命中）+ 本地字符三元组余弦重排，纯标准库、无需联网即可检索；命中的原文片段注入提示词，模型被要求标注出处。
- 索引在后台线程进行，界面显示进度；设置里可调整块大小、引用数量、材料字符预算、OCR DPI/页数上限。

### 3. 题库（用户数据库）
- 表结构：`problems`（题目/答案/解答/分类/题型/难度/方法/标签/笔记/掌握度/收藏/来源/会话）、`problem_types`（分类与题型字典）、`books`、`chunks`、`sessions`、`messages`。
- 首次运行内置 28 个常见数学分支的题型字典，可在题库页随时新增分类/题型。
- 对话结束时自动生成题目记录，并用一次轻量 LLM 调用自动标注分类、题型、难度、核心方法、标签；也可手动编辑。
- 筛选：关键词、分类、题型、难度、掌握度、只看收藏；导出 JSON / Markdown。

### 4. 设置
- API Key / 接口地址 / 文本模型（默认 `deepseek-chat`；推理可换 `deepseek-reasoner`）/ **识图模型（默认 `deepseek-flash`）**、温度、最大 tokens、超时、流式开关、图片 OCR 开关。
- 讲解难度定位：自动 / 基础 / 进阶 / 竞赛 / 考研。
- 检索开关、引用片段数、材料字符预算、块大小/重叠、扫描件 OCR 开关与参数。
- 数据目录、备份数据库、清空对话、重建资料库索引。

---

## 数据位置

| 内容 | 位置 |
| --- | --- |
| 配置 / API Key | `%APPDATA%\MathGuide\config.json` |
| 数据库（题库、对话、索引） | `%APPDATA%\MathGuide\mathguide.db` |
| 日志 | `%APPDATA%\MathGuide\mathguide.log` |

便携模式：在 exe 同目录建一个 `data` 文件夹，数据就会写在该目录内（也可用环境变量 `MATHGUIDE_DATA` 指定任意目录）。

Key 也可以通过环境变量 `MATHGUIDE_API_KEY` 或 `DEEPSEEK_API_KEY` 提供，或写在数据目录的 `.env` 里：

```
MATHGUIDE_API_KEY=sk-xxxx
```

---

## 从源码运行 / 构建

```powershell
# 环境
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:PYTHONPATH = "src"

# 运行
.\.venv\Scripts\python -m mathai

# 离线测试（不需要网络）
.\.venv\Scripts\python tests\run_tests.py

# 打包单文件 exe  -> dist\AI数学助手.exe
.\build\build.ps1 -SkipDeps
```

依赖：Python ≥ 3.10（Tk 需带 ttk）、PyMuPDF（PDF/OCR 渲染）、python-docx（DOCX，缺失时回退到原始 XML 解析）、tkinterdnd2（拖拽，缺失时自动降级）。

---

## 发布到 GitHub / 自动更新

### 维护者：发布一个新版本

1. 改版本号（`tools/release.py --bump` 或手动改三处：`src/mathai/__init__.py`、`pyproject.toml`、`build/version_gui.txt`）。
2. 运行发布脚本，按提示输入 GitHub Personal Access Token（**只在内存里用，不写盘**）：

```powershell
.\.venv\Scripts\python tools\release.py --bump 1.2.0
# 等价的 PowerShell 包装（ASCII，兼容 PS 5.1）：
# .\build\release.ps1 -Bump 1.2.0
```

脚本会依次完成：

| 步骤 | 说明 |
| --- | --- |
| 校验 token | `GET /user`，拿到账号名 |
| 检测/创建仓库 | 没有 `mathguide` 就创建 public 仓库，已存在则复用 |
| 发布源码 | 通过 GitHub Git Data API 把工作区打成一个 commit 推到 `main`（不依赖本机 git、不把 token 写进 remote） |
| 构建 exe | 调 `build/mathguide.spec` 生成 `dist\AI数学助手.exe` |
| 生成清单 | `dist\latest.json`（版本/下载地址/SHA256/大小/说明）+ `dist\SHA256SUMS.txt` |
| 创建 Release | tag 为 `v1.2.0`，上传 exe、`latest.json`、`SHA256SUMS.txt` |
| 备份清单 | 同时把 `latest.json` 写一份到 `main` 分支（`raw.githubusercontent.com/<owner>/mathguide/main/latest.json`） |

常用参数：`--dry-run`（只检查+构建不上传）、`--skip-source`（只发 Release）、`--skip-build`（复用已有 exe）、`--repo owner/name`、`--notes "..."`、`--prerelease`。
也支持无人值守：`--token-env GITHUB_TOKEN` 从环境变量取 PAT。

仓库结构还包含 `.github/workflows/ci.yml`：推送到 `main` 时自动跑离线测试、构建 exe 并跑 `--selftest`。

### 用户端：自动更新

- 启动后（打包 exe 且距上次检查超过 24 小时）静默检查一次 GitHub Releases 的 `latest.json`；有新版本时顶部出现提示条，可 **下载并更新**。
- 下载走流式、带进度与会话内取消；完成后校验 SHA256，再生成 `apply_update.bat`：等当前进程退出 → 备份旧 exe 为 `.old` → 覆盖 → 失败自动回滚 → 重启新版本（带 `--updated` 参数，避免循环）。
- 只替换程序本体；`%APPDATA%\MathGuide` 下的配置、题库、资料库、索引都不动。
- 设置 → **版本与更新**：当前版本、清单地址（可手填）、启动自动检查开关、立即检查、下载并更新、查看更新日志、打开发布页。
- 清单格式（发布脚本自动生成）：

```json
{
  "version": "1.2.0",
  "published_at": "2026-12-03T10:00:00Z",
  "url": "https://github.com/<owner>/mathguide/releases/download/v1.2.0/AI%E6%95%B0%E5%AD%A6%E5%8A%A9%E6%89%8B.exe",
  "sha256": "…64 hex…",
  "size": 49535270,
  "notes": "更新说明",
  "min_version": "1.0.0",
  "force": false
}
```

- 自检：`AI数学助手.exe --updatecheck [清单地址]`，结果写入 `%TEMP%\mathguide-updatecheck.txt`（退出码 0 表示检查成功）。
- 只接受 HTTPS（本地测试允许 `http://127.0.0.1`）；网络失败不会弹窗打扰，手动检查时才显示原因。

---

## 目录结构

```
mathai/
├─ .github/workflows/ci.yml  推送即跑测试 + 构建自检
├─ build/            图标生成、PyInstaller spec、版本信息、打包脚本
├─ tools/release.py  一键建仓/发源码/构建/发布 Release
├─ src/mathai/
│  ├─ app.py         主窗口、首次运行引导、更新横幅与设置联动
│  ├─ chat.py        对话面板（引导式教学、流式渲染、引用、图片上传）
│  ├─ library.py     资料库面板（导入、索引进度、原文预览）
│  ├─ problems.py    题库面板（筛选、编辑、导出）
│  ├─ settings.py    设置面板（含版本与更新）
│  ├─ updater.py     更新检查 / 下载校验 / 替换重启
│  ├─ attachments.py 图片与文本附件处理
│  ├─ api.py         DeepSeek Chat Completions + OCR 客户端（纯标准库）
│  ├─ prompts.py     教学提示词（思路 / 解答 / 拓展 / 出题 / 自动标注）
│  ├─ books.py       PDF/TXT/MD/DOCX/EPUB 解析 + 扫描页 OCR
│  ├─ indexing.py    后台索引服务
│  ├─ retrieval.py   切块、FTS5 查询、混合重排、引用上下文
│  ├─ storage.py     SQLite 存储（会话/消息/题库/资料库）
│  ├─ latexmath.py   宽容的 LaTeX 解析与 Unicode 渲染
│  ├─ render.py      Markdown + 公式 → 可显示的样式片段
│  └─ ui.py          主题与小部件
└─ tests/run_tests.py 离线测试（渲染、切块、检索、存储、解析、提示词、更新器）
```


---

## 已知限制

- 公式为 **Unicode 线性排版**，不是排版引擎级渲染：多层嵌套分式/矩阵会以括号与多行形式近似显示；需要原样 LaTeX 时用「复制回答」。
- 扫描版 PDF 的 OCR 依赖网络与 API 配额，页数多时耗时明显；建议在设置中限制 OCR 页数或先导入文字版。
- 资料库检索是词法级（FTS + 字符 n-gram），不做向量语义检索；对中英文混合的教材已够用，但同义改写很大的提问可能召回不全。
- 回答质量取决于所选模型与提示词，数学内容请自行校验；助手会标注「资料库未覆盖」的情形，请勿把生成内容当作教材原文。
- 首次运行 exe 会在 `%TEMP%` 解压运行时文件（one-file 打包的固有行为），启动约 2–5 秒。
