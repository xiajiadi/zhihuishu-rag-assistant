# 智慧树 AI 智慧课程练习助手（RAG 版）

一个面向智慧树「AI 智慧课程」练习的 Windows 本地辅助工具。它使用 Playwright 操作本机 Microsoft Edge，结合本地教材 RAG 和大模型分析题目，并以智慧树提交后的逐题判分结果核验练习是否完成。

> **项目目标不是把掌握度刷到 100%。** 完成标准是：某个知识点的一整套练习题全部作答，并且平台结果页逐题判定全部正确。若平台显示 97% 或 98%，但本轮所有题目已经全部正确，就按完成处理，不再为了百分比重复刷题。

## 功能

- **教材优先 RAG**：读取用户自己的 DOCX 教材，按章节切分文本，使用中文字符二元组/三元组 BM25 检索相关段落，再将证据交给模型。
- **历史参考题检索**：可选导入用户自己整理的参考题 DOCX；不要求必须有历史题库，也不限定题目数量。
- **模型知识回退**：教材检索不到足够证据时，可让模型结合自身知识尝试作答；答案来源会明确标为「AI-自身知识」，不会伪装成教材结论。
- **逐题核验**：读取题目、选项、提交状态和平台结果页；平台判分全对才会写入“已完成”断点。
- **题目留痕**：本地 JSONL 记录题干、选项、候选答案、实际选择、来源、教材证据编号和平台判分，便于复盘。
- **断点续接**：记录当前课程/班课、已核验全对的知识点和确认无练习卷的节点。
- **图片题支持**：对页面中的图片题截图后交给支持视觉输入的模型分析。
- **本地控制台**：登录状态、课程列表、模型配置、运行日志和停止控制集中在浏览器页面。

## 完成规则（重要）

1. 一个知识点有练习卷时，必须完成整套题目。
2. 只有平台结果页已读取、题目数量核对一致、且每道题都判定正确，才记为「已完成」。
3. 97%、98% 等掌握度数值只作平台状态参考，不作为完成条件。
4. 平台明确返回 questionNum=0 的知识点记录为「无练习卷」，不算漏题。
5. 页面加载失败、题目数不一致、平台判分缺失或答案映射失败，不会被误记为完成。
6. 达到最大重试轮数仍未全对的知识点保持未完成，之后可人工检查或重新运行。

## 技术原理

~~~text
用户教材 DOCX
    │
    ▼
正文提取 → 章节/小节识别 → 文本分块 → 本地 BM25 索引
                                      │
智慧树题目/选项 ───────────────────────┤
                                      ▼
                             检索教材与相关参考题
                                      │
                                      ▼
                         DeepSeek / Gemini 生成候选答案
                                      │
                                      ▼
                              选项映射与页面校验
                                      │
                                      ▼
                              用户确认 / 提交练习
                                      │
                                      ▼
                         智慧树结果页逐题判分核验
                                      │
                     ┌────────────────┴───────────────┐
                     ▼                                ▼
              全部正确：保存断点                有错/未核验：不算完成
~~~

RAG 使用轻量级本地 BM25 检索，不需要向量数据库、Embedding 模型或 GPU。模型只负责分析候选答案；平台结果页才是是否答对的最终判据。

## 环境要求

- Windows 10/11
- Python 3.10+
- Microsoft Edge
- DeepSeek API Key（默认）或 Gemini API Key
- 你有权使用的课程教材 DOCX

## 快速开始

### 1. 下载项目并安装

在 GitHub 页面选择 Code → Download ZIP，解压后双击 setup.cmd。

脚本会创建 .venv、安装依赖、生成本地 config.json 和 resume.json。

也可以手动执行：

~~~powershell
py -3 -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt
Copy-Item config.example.json config.json
Copy-Item resume.example.json resume.json
~~~

### 2. 配置 API Key

打开项目根目录的 config.json，填入自己的密钥：

~~~json
{
  "provider": "deepseek",
  "deepseek_api_key": "sk-替换成你自己的Key",
  "deepseek_base_url": "https://api.deepseek.com",
  "deepseek_model": "deepseek-flash"
}
~~~

也可以启动控制台后，在「设置」中填写 API Key 并点击「保存设置」。密钥只保存在本机 config.json，该文件已加入 .gitignore。

如使用 Gemini，将 provider 改为 gemini 并填写 gemini_api_key。如果同时配置两家，程序可在主模型调用失败时尝试备用模型。

### 3. 放入自己的学习资料

将教材放入：

~~~text
study_sources/
└── textbook.docx
~~~

教材是 RAG 的必要输入。可选地，将自己有权使用的历史练习整理为：

~~~text
study_sources/
└── reference_questions.docx
~~~

参考题 DOCX 建议使用清晰的题号、题型、题干、选项和答案格式。没有参考题文件也能运行；程序会跳过历史题检索，仅使用教材 RAG 和模型知识回退。

首次启动时自动提取教材、建立本地索引，并尝试导入可选参考题。教材、参考题和生成的索引都只保存在本机。

### 4. 启动

双击 start.cmd，然后访问：

http://127.0.0.1:8787

在控制台中：
1. 点击「登录智慧树」，在弹出的 Edge 窗口中由本人扫码/登录。
2. 选择自己的 AI 智慧课程。
3. 在设置中测试 AI 连通性。
4. 建议先使用预演模式检查题目读取与答案映射，再运行正式练习。
5. 需要停止时使用控制台的停止按钮。

验证码、扫码、人机验证和登录过期需要用户本人处理；本项目不绕过网站访问控制。

## 本地文件说明

| 文件/目录 | 用途 | 是否上传 GitHub |
|---|---|---|
| config.example.json | 无密钥的配置模板 | 是 |
| config.json | 用户自己的 API Key 和配置 | **否** |
| study_sources/ | 用户自己的教材和参考题 | **否** |
| textbook_index.json | 自动生成的教材索引 | **否** |
| reference_questions.json | 自动生成的参考题结构化记录 | **否** |
| question_bank.json | 本地题库缓存 | **否** |
| answer_history.jsonl | 个人答题与判分历史 | **否** |
| resume.json | 课程/班课 ID 与个人断点 | **否** |
| browser_profile/ | Edge 登录态和浏览器数据 | **否** |

如果要切换到另一门课或另一个班课，先备份并删除本地 resume.json，重新启动后会绑定新选择的课程。不要把自己的 resume.json 发到公开仓库。

## 项目结构

- shuati.py：课程知识点导航、题目读取、练习流程和页面交互。
- study_kb.py：DOCX 提取、文本分块、BM25 检索、参考题导入和答题留痕。
- ai_client.py：DeepSeek/Gemini API 调用、结构化答案与教材证据提示。
- grounded_runtime.py：RAG 答案解析、选项映射、提交检查、平台结果核验。
- review_gui.py：课程绑定、断点续接和完成规则。
- webgui.py + static/index.html：本地 Web 控制台。
- question_bank.py：带来源优先级的本地答案缓存。

## 安全与使用边界

- 只使用自己有权访问的课程、教材和题目资料。
- 不要公开 API Key、浏览器配置、课程 ID、个人题库或答题历史。
- AI 输出是候选答案，不保证正确；必须以平台结果页判分为准。
- 遇到题目无法读取、答案无法可靠映射或结果页无法核验时，程序不会把该知识点标记为完成。
- 使用前请确认符合学校课程要求和智慧树平台规则。

## 许可与来源

本项目基于 [Cetirzine/zhihuishu-auto-mastery](https://github.com/Cetirzine/zhihuishu-auto-mastery) 的开源实现继续开发。保留原项目 MIT License，并在此基础上增加教材 RAG、来源分级、逐题判分核验和可复现的课程断点管理。详见 NOTICE.md。
