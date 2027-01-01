# Vela 词帆 v1.0.0 发布声明

| 项目 | 内容 |
| --- | --- |
| 版本号 | v1.0.0 |
| 发布日期 | 2027-01-01 |
| 发布内容 | Windows x64 安装包、Linux x64 安装包、完整源代码 |
| 适用平台 | Windows 10 / 11（x64）、主流 x86_64 Linux 桌面发行版 |

## 一、版本说明

Vela 词帆（Vela，拉丁语意为「帆」，亦为南天星座船帆座）是一个用 Python 与 Flet 编写的英语词汇学习桌面应用。本版本为项目的首个正式发布版本，对应代码仓库标签 `v1.0.0`，版本号记录在 `pyproject.toml` 的 `version` 字段。

本次发布不包含任何破坏性变更，也不涉及旧版本数据迁移：程序首次启动时会自动创建数据目录并写入内置词库。

## 二、本次发布包含的安装包

| 文件名 | 平台 | 说明 |
| --- | --- | --- |
| `Vela-1.0.0-windows-x64.zip` | Windows x64 | 解压后运行 `Vela.exe`，无需安装 Python |
| `Vela-1.0.0-linux-x64.tar.gz` | Linux x64 | 解压后运行 `Vela` 可执行文件，需系统提供 GTK3 等运行库 |

两个安装包均由 GitHub Actions 在官方镜像上自动构建：Windows 包在 `windows-latest` 上构建，Linux 包在 `ubuntu-22.04` 上构建，构建配置见 `.github/workflows/build.yml`。

## 三、主要功能

- 单词义项练习：从词库读取单词、词性与中文义项，按正确率加权出题
- 三种题型：词义选择、拼写、听音选词，并支持语境辨义
- 七种练习模式：全部单词、只练错题、未练习、生疏、模糊、熟练、今日待复习
- 艾宾浩斯间隔复习（SRS）：按答题结果自动安排下次复习日期
- 情景填空练习：句子中挖空，答案限定为词库内的单词
- 独立背单词模式：可选择隐藏释义或隐藏单词，单击遮盖区域切换显示
- 多词库与分组管理：支持新建、导入、导出、重命名、删除，以及批量移动单词
- 错题本：统计作答次数、全对次数、正确率与漏选义项，支持按错误率排序和重置
- 高考拓展：词形变化、派生词、短语搭配与词根助记
- 自动备份：每次修改数据前将词库、句子库与错题本快照保存到 `backups/`，保留最近 10 份

## 四、安装与运行

### Windows

1. 下载 `Vela-1.0.0-windows-x64.zip`。
2. 解压到任意目录，建议路径中不要包含特殊字符。
3. 双击 `Vela.exe` 启动。首次启动需要解包运行时，速度明显慢于后续启动。

由于发布包未做代码签名，Windows SmartScreen 可能提示「未知发布者」，选择「更多信息」后点击「仍要运行」即可。

### Linux

```bash
tar -xzf Vela-1.0.0-linux-x64.tar.gz
cd Vela
chmod +x Vela
./Vela
```

若启动报缺少库文件，请安装 GTK3 与 GStreamer 运行库，Debian / Ubuntu 系可执行：

```bash
sudo apt install libgtk-3-0 libsecret-1-0 libgstreamer1.0-0
```

在 Wayland 会话下，程序无法自行定位窗口位置，属协议限制；如需固定窗口位置可用 `GDK_BACKEND=x11 ./Vela` 以 XWayland 启动。

## 五、数据存放位置

打包版本的数据保存在用户数据目录，升级或重新解压安装包都不会覆盖学习记录：

| 平台 | 数据目录 |
| --- | --- |
| Windows | `%APPDATA%\EnglishStudy` |
| Linux | `~/.local/share/english-study` |

目录内包含 `words.json`、`wordbooks.json`、`wordbooks/`、`sentences.json`、`wrong_book.json`、`settings.json` 与 `backups/`。需要迁移或备份时，直接复制整个目录即可。也可以通过环境变量 `ENGLISH_STUDY_DATA` 指定其它数据目录。

源码运行时数据保存在项目目录内，便于随项目一起拷走。

## 六、从源码运行

```bash
python3 -m pip install "flet[desktop]==1.0.3"
python3 main.py
```

Web 版本可通过以下命令启动：

```bash
python3 run_web.py --port 8000
```

## 七、已知限制

- 高考拓展数据 `word_extensions.json` 属于本地生成数据，不随安装包分发；需要该功能时可在数据目录执行 `python build_extensions.py` 生成
- 未提供 macOS 安装包，macOS 用户可使用源码方式运行
- 未做代码签名，Windows 与部分 Linux 发行版可能给出安全提示
- Linux 安装包仅在 Ubuntu 22.04 上完成构建验证，其它发行版需自行确认 GTK3 依赖

## 八、问题反馈

如遇缺陷或有功能建议，请在代码仓库的 Issues 页面提交，并附上操作系统版本、程序版本号与复现步骤。

## 九、声明

本项目为个人学习用途发布，词库与句子内容仅供英语学习参考。安装包与源代码按现状提供，作者不对使用过程中产生的数据丢失或其它损失承担责任，建议定期备份数据目录。
