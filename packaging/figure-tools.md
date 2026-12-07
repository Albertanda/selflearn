# 安装本地图解工具

SelfLearn 可以直接读取 PDF 的文字与矢量、PPTX 原生文字与图表，以及与 Word 对象关联的图表。专业识别器独立安装。进入「设置 → 文档解析 → 图解专用工具」可查看每个工具的状态，用内置公开内容运行本机自测。自测的输入是生成的小图或乙烷结构。通过自测只代表该版本能处理约定样例。

## 运行环境

Linux 或 WSL 的服务环境需要可运行的 `bubblewrap` 与 `prlimit`（Ubuntu 的 `util-linux` 包）。专用进程通过只读挂载访问工具及其模型，在独立临时目录处理输入，禁用网络并限定时间与输出。把下列部署变量设置在启动 SelfLearn 后端的环境中，使用绝对路径。多用户部署由管理员统一配置。

| 工具 | 安装及配置 | 自测 |
|---|---|---|
| ChemDraw 原生结构 | 安装 Open Babel，例如 Ubuntu 的 `apt install openbabel`。默认查找 `obabel`，也可用 `SELFLEARN_OBABEL` 指定。本机安装须提供 CDX 输入和 MOL 输出插件。 | 两个碳原子、一根键 |
| 化学结构图片 | 安装无头 Java，从 Maven Central 获取 `gov.nih.ncats:molvec:0.9.8` 的 `jar-with-dependencies` 发行包并核对发布摘要。将 `SELFLEARN_MOLVEC_JAR` 指向 JAR。默认查找 `java`，也可用 `SELFLEARN_FIGURE_JAVA` 指定。 | 四个碳原子、三根键 |
| 图注 OCR | 在独立虚拟环境安装适配硬件的 PaddlePaddle、PaddleOCR 及 DocVLM 推理依赖。下载完整的 PaddleOCR-VL-1.6 权重，将 `SELFLEARN_CAPTION_PYTHON` 指向该环境的 Python，`SELFLEARN_CAPTION_MODEL` 指向模型目录。 | 读取印出的编号 27 |
| 图表转表格 | 另建 Paddle 环境，使用 `paddlex.create_predictor("PP-Chart2Table", ...)` 及配套 PP-Chart2Table 权重。验证过的推理组合为 PaddlePaddle 3.2.1 和 PaddleX 3.3.6。`SELFLEARN_CHART_PYTHON` 指向 Python，`SELFLEARN_CHART_MODEL` 指向模型目录。 | 三类柱与 10、20、30 分别对应 |

同一 Paddle 环境可用 `SELFLEARN_PADDLE_PYTHON` 作为两个 Python 路径的默认值。离线解包至独立目录的 PaddleX 可用 `SELFLEARN_CHART_PADDLEX_DIR` 指定，其中须有 `paddlex/` 和发行版元数据。默认在 CPU 上运行。使用可用 CUDA/WSL 驱动时，显式设置 `SELFLEARN_FIGURE_DEVICE=gpu:0`。模型下载和环境安装在运维阶段完成。

自测回执存于服务账户的 `~/.cache/selflearn/figure-tools`，可用 `SELFLEARN_FIGURE_PROBE_DIR` 更换目录。更换模型、运行时或设备后重新自测。存储应由服务账户写入。工具按配置分别启用。OCR 给出的结构、估值和表格仍进入候选核对流程，不能自动证明键级、对象归属或曲线末端的读数。

上游安装与模型资料见 [Open Babel](https://openbabel.org/docs/Installation/install.html)、[MolVec](https://github.com/ncats/molvec)、[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) 和 [PaddleX](https://github.com/PaddlePaddle/PaddleX)。
