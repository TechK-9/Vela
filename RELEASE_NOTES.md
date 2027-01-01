# Vela 词帆 v1.1.1 发布声明

| 项目 | 内容 |
| --- | --- |
| 版本号 | v1.1.1 |
| 发布日期 | 2027-01-02 |
| 发布内容 | Windows x64 安装包、Debian / Ubuntu x64 安装包、Linux 绿色包、完整源代码 |
| 适用平台 | Windows 10 / 11（x64）、主流 x86_64 Linux 桌面发行版 |

## 一、版本说明

本版本为打包调整版本，对应代码仓库标签 `v1.1.1`，功能与 v1.1.0 相同，主要变化是补齐分发产物：Windows 除压缩包外直接提供可双击运行的 `Vela.exe`，Linux 除绿色压缩包外新增 Debian 安装包（`.deb`），可直接用 `dpkg` 安装并从应用菜单启动。版本号记录在 `pyproject.toml` 的 `version` 字段。

## 二、本次发布包含的安装包

| 文件名 | 平台 | 说明 |
| --- | --- | --- |
| `Vela-1.1.1-windows-x64.exe` | Windows x64 | 单文件可执行程序，双击即运行，无需安装 Python |
| `Vela-1.1.1-windows-x64.zip` | Windows x64 | 压缩包形式，解压后运行 `Vela.exe` |
| `Vela-1.1.1-linux-amd64.deb` | Debian / Ubuntu x64 | 用 `dpkg -i` 安装到 `/opt/vela`，注册命令 `vela` 与桌面菜单 |
| `Vela-1.1.1-linux-x64.tar.gz` | 其它 Linux x64 | 绿色包，解压后直接运行 `Vela` |

所有产物均由 GitHub Actions 在官方镜像上自动构建：Windows 包在 `windows-latest` 上构建，Linux 包与 Debian 包在 `ubuntu-22.04` 上构建，构建配置见 `.github/workflows/build.yml`，Debian 包由 `packaging/build_deb.sh` 生成。

## 三、功能（继承 v1.1.0）

- 义项级词性：词库中的每个中文义项可以单独标注词性（例如 `n.` 与 `vt.` 分属不同义项），内置词库已为 328 个多词性词条、879 条义项完成标注。词义题的选项徽章、单词详情、背单词与词库表格都会按义项显示对应词性，不再把一个词的多个词性混在一起。
- 看义选词题型：题干显示检测词的词性与中文义项，要求从英文选项中选出对应的单词（标准难度 4 个选项，挑战与精通依次增加），选项附带各自词性徽章。该题型可单独选择，也会混入挑战 / 精通的「随机混合」池。
- 答题后可选择跳题方式：练习设置新增「答题后」一行，可在「手动下一题」与「自动下一题」之间切换。自动模式在提交答案或点击「不知道」后先停留约 1 秒展示解析，再进入下一题；最后一题不自动跳转，保证结算界面可见。该选择会保存到 `settings.json`。
- 本轮错题回顾：本轮结算操作栏新增「查看本轮错题」，弹窗按序号列出本轮答错的单词、词性与中文义项，可直接在弹窗内选择「只重做这些错题」。
- 背单词模式支持宽屏多列：窗口放大后自动按 2 至 3 列排布单词卡片；窄窗口仍保持单列。
- 词义题选项与词性错位已修复，答题结果横幅在窄宽度下的灰色长框已修复。

## 四、本次打包相关变化

- Windows 产物新增单文件 `Vela.exe`：程序本体已是单文件打包，下载后可直接双击运行，不再必须解压 zip。
- Linux 产物新增 Debian 安装包：程序安装到 `/opt/vela`，命令入口为 `/usr/bin/vela`，同时注册 `/usr/share/applications/vela.desktop` 与 256x256 图标，依赖声明为 `libgtk-3-0`（或 `libgtk-3-0t64`）、`libsecret-1-0`（或 `libsecret-1-0t64`）与 `libgstreamer1.0-0`。
- 保留原有 `zip` 与 `tar.gz` 两种绿色包，方便不想写入系统目录的用户直接解压使用。

## 五、升级提示

- 从旧版本升级时，直接用新安装包覆盖旧文件即可，个人进度数据（错题本、练习设置）不会丢失。
- 使用 Debian 包首次安装后，数据仍保存在用户目录（Linux 为 `~/.local/share/english-study`），不会写入 `/opt/vela`。
- 打包版本的数据目录只在首次启动时写入内置词库，因此**已有 v1.0.0 数据的用户不会自动获得 v1.1.0 新增的义项级词性标注**。如需使用新版词库数据：
  1. 关闭程序；
  2. 备份并删除数据目录中的 `words.json`、`wordbooks.json` 与 `wordbooks/`；
  3. 重新启动程序，会重新释放当前版本的内置词库。
  个人进度文件（`wrong_book.json`、`settings.json`）无需删除，错题本按单词名记录，仍可继续使用。如果你自建过词库，请先导出再执行上述步骤，或直接保留旧词库数据继续使用。
- 词库文件新增可选的 `senses` 字段，缺少该字段的旧词库仍可正常读取，程序会回退为整词词性。

## 六、安装与运行

### Windows

下载 `Vela-1.1.1-windows-x64.exe` 后双击运行即可；也可以下载 `Vela-1.1.1-windows-x64.zip`，解压到任意目录后运行 `Vela.exe`，建议路径中不要包含特殊字符。首次启动需要解包运行时，速度明显慢于后续启动。

由于发布包未做代码签名，Windows SmartScreen 可能提示「未知发布者」，选择「更多信息」后点击「仍要运行」即可。

### Debian / Ubuntu

```bash
sudo dpkg -i Vela-1.1.1-linux-amd64.deb
```

若提示缺少依赖，执行 `sudo apt install -f` 补装后即可。安装完成后可从应用菜单打开「Vela 词帆」，或在终端执行：

```bash
vela
```

卸载：

```bash
sudo dpkg -r vela
```

### 其它 Linux 发行版

```bash
tar -xzf Vela-1.1.1-linux-x64.tar.gz
cd Vela
chmod +x Vela
./Vela
```

若启动报缺少库文件，请安装 GTK3 与 GStreamer 运行库，Debian / Ubuntu 系可执行：

```bash
sudo apt install libgtk-3-0 libsecret-1-0 libgstreamer1.0-0
```

在 Wayland 会话下，程序无法自行定位窗口位置，属协议限制；如需固定窗口位置可用 `GDK_BACKEND=x11 ./Vela` 以 XWayland 启动。

## 七、数据存放位置

打包版本的数据保存在用户数据目录，升级或重新解压安装包都不会覆盖学习记录：

| 平台 | 数据目录 |
| --- | --- |
| Windows | `%APPDATA%\EnglishStudy` |
| Linux（含 deb 安装） | `~/.local/share/english-study` |

目录内包含 `words.json`、`wordbooks.json`、`wordbooks/`、`sentences.json`、`wrong_book.json`、`settings.json` 与 `backups/`。需要迁移或备份时，直接复制整个目录即可。也可以通过环境变量 `ENGLISH_STUDY_DATA` 指定其它数据目录。

源码运行时数据保存在项目目录内，便于随项目一起拷走。

## 八、从源码运行

```bash
python3 -m pip install "flet[desktop]==1.0.3"
python3 main.py
```

Web 版本可通过以下命令启动：

```bash
python3 run_web.py --port 8000
```

## 九、已知限制

- 高考拓展数据 `word_extensions.json` 属于本地生成数据，不随安装包分发；需要该功能时可在数据目录执行 `python build_extensions.py` 生成
- 「自动下一题」按固定约 1 秒停留，暂不支持自定义停留时长
- Debian 包只提供 amd64 架构，未提供 arm64 与 rpm 包
- 未提供 macOS 安装包，macOS 用户可使用源码方式运行
- 未做代码签名，Windows 与部分 Linux 发行版可能给出安全提示
- Linux 产物仅在 Ubuntu 22.04 上完成构建验证，其它发行版需自行确认 GTK3 依赖

## 十、问题反馈

如遇缺陷或有功能建议，请在代码仓库的 Issues 页面提交，并附上操作系统版本、程序版本号与复现步骤。

## 十一、声明

本项目为个人学习用途发布，词库与句子内容仅供英语学习参考。安装包与源代码按现状提供，作者不对使用过程中产生的数据丢失或其它损失承担责任，建议定期备份数据目录。
