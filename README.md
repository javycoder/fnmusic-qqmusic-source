# fnmusic-qqmusic-source

**QQ 音乐音乐源插件 —— fnmusic 扩展「音乐源实现规范 v1」的示例实现。**

> 本仓库**仅作为音乐源实现示例**：演示如何按 [fnmusic-ext](https://github.com/javycoder/fnos_music_ext)
> 的音乐源规范实现一个第三方音乐源（清单、ASGI 进程、能力接口、安装/卸载命令）。
> 有其他音乐源需求的请自行实现，本项目仅做演示使用，不保证长期可用或适配上游变更。

---

## 免责声明

- 本项目与腾讯公司及 QQ 音乐**没有任何关联**，未获得其授权或认可。
- 本项目仅供个人学习、研究音乐源插件接口之用，**请勿用于任何商业用途**。
- 本项目**不破解音乐文件、不破解音乐源**，**不请求也不解密任何加密格式**（不使用
  `EncryptedSongFileType`，忽略返回的 `ekey`），只请求 QQ 音乐接口提供的明文档位。
- 本项目**不绕过任何版权保护或付费限制**：权益跟随登录账号，只提供当前账号有权
  收听的内容；未登录或账号无权益的曲目会如实失败，不会返回试听/破解地址冒充成功。
- 请尊重版权、支持正版。使用本项目产生的一切后果由使用者自行承担；如有侵权
  相关问题请联系仓库维护者删除。

---

## 它做什么

遵循 fnmusic 扩展的「音乐源实现规范 v1」（主仓库 `docs/MUSIC_SOURCE_SPEC.md`），
基于 [qqmusic-api-python](https://github.com/L-1124/QQMusicApi)（GPL-3.0-or-later）实现：

| 能力 | 说明 |
| :--- | :--- |
| `search` | 单曲搜索（分页，支持 `page` / `offset`） |
| `track` | 曲目详情补全（封面、时长、档位、`meta`） |
| `stream` | 按档位取直链（`kind=url`，明文音频，全部 `storable=true`） |
| `lyric` | 歌词正文（含翻译 `tlyric`；不提供罗马音） |
| `catalog` | 歌曲 / 专辑 / 歌手 / 歌单搜索、专辑详情、歌手详情与作品、排行榜 |
| `account` | 扫码登录（QQ / 微信）、登录状态、登出、账号歌单与歌单曲目 |

清单里声明了搜索结果来源前缀 `titlePrefix: "QQ"`：宿主在搜索结果标题前显示 `[QQ] 晴天`；
音乐源不返回/不声明该字段时宿主不加任何来源标记（见主仓库规范 §3）。

音质档位映射（只用明文档位，不提供 Hi-Res）：

| 规范档位 | QQ 明文档位 |
| :--- | :--- |
| `standard` 标准 | MP3 128k（`MP3_128`） |
| `higher` 较高 | AAC 192k（`ACC_192`） |
| `exhigh` 极高 | MP3 320k（`MP3_320`） |
| `lossless` 无损 | FLAC（`FLAC`） |
| `jymaster` 超清母带 | 臻品母带（`MASTER`，24Bit/192kHz） |
| `sky` 沉浸声 | 臻品音质 2.0 / 5.1 / 7.1.4 / 杜比全景声（`ATMOS_*` 明文变体） |

权益跟随登录账号：逐条以 QQ 接口返回的 `result == 0` 且 `purl` 非空为准；非标准档
无权益返回 `quality_unavailable`（宿主自动逐级降档），标准档也无权益返回
`no_permission`。**不提供任何加密格式的解密，因此不播放加密格式。**

---

## 前置要求

- fnmusic-ext **3.5.0 及以上**（提供 `sourcectl.sh` 与插件槽位 `source-plugin`）；
- 运行环境自带 Python 3.11+（Docker 形态在 `fnmusic-sources` 容器内执行，原生形态用
  `.venv-sources`）；
- 依赖 `qqmusic-api-python==0.9.1` 由安装命令自动装进插件目录 `.lib/`，无需手动安装。

## 安装

```bash
git clone https://github.com/javycoder/fnmusic-qqmusic-source.git
cd fnmusic-qqmusic-source

# 自动定位 fnmusic-ext 部署目录（/var/lib/fnmusic-ext/deployment 登记的 base）
sudo ./install.sh

# 也可以显式指定部署目录 / 原生形态 / 隔离目录（测试用）
sudo ./install.sh --prefix /vol1/1000/fnmusic_ext
sudo ./install.sh --native
sudo ./install.sh --base /tmp/fnmusic-isolated

# 或直接把 zip / 目录 / URL 交给安装命令
sudo ./install.sh https://github.com/javycoder/fnmusic-qqmusic-source/archive/refs/heads/main.zip
```

`install.sh` 只做两件事：定位 fnmusic-ext 部署目录，然后转调宿主唯一的安装入口
`sourcectl.sh install`（校验清单 → 装依赖到 `.lib/` → 冒烟检查 → 失败回滚）。

安装**不会自动启用**（音乐源保持单选）。安装完成后：

1. 打开管理页「音乐源（单选）」：会多出一张 **QQ 音乐** 卡片（卸载后自动隐藏）；
2. 选中「QQ 音乐」并点「保存并生效」；
3. 如需播放付费/高音质内容，用账号扫码登录（见下节）。

## 扫码登录

管理页目前只内置了网易云扫码面板；QQ 音乐登录由插件自己的 `account` 能力提供，
可用仓库里的单文件脚本在 NAS 上完成：

```bash
# 默认连接 http://127.0.0.1:8776（fnmusic-ext 的插件槽位端口）
python3 tools/qq_login.py --type qq     # 手机 QQ 扫码
python3 tools/qq_login.py --type wx     # 微信扫码
```

脚本调用插件生成二维码并保存为 `qqmusic-qr-<type>.png`，轮询到确认后提示登录成功。
登录凭据由插件保存在 fnmusic-ext 的数据卷状态目录
`<sources-data>/source-state/qqmusic/`（权限 `0600`），本脚本不接触凭据。
未登录时仍可搜索、试听免费曲目（标准档）；付费/高音质曲目会如实返回无权益。

## 卸载

```bash
sudo ./uninstall.sh            # 卸载，默认保留状态目录（登录态，重装可沿用）
sudo ./uninstall.sh --purge    # 同时删除状态目录（登录凭据等）
```

若 QQ 音乐正是当前音源，卸载会先把 `FNMUSIC_SOURCE` 置空并停用插件进程；卸载后
管理页「音乐源」里的「QQ 音乐」卡片自动消失。

## 运行测试

单元测试不访问网络（上游用可编程的替身），需要测试专用的依赖：

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
python3 -m pytest
```

## 一致性自检

仓库附带宿主的单文件检查脚本（仅标准库，可对任意运行中的音乐源执行）：

```bash
python3 tools/check_source_contract.py --base-url http://127.0.0.1:8776 \
    --query "夜、萤火虫和你" --manifest manifest.json
```

它会核对清单、健康检查、各能力信封、搜索 / 详情 / 取流 / 歌词等链路（只读，不修改
任何东西；`--skip-stream` 可跳过取流，`--probe-audio` 仅对音乐源自身地址取有界前缀）。

## 目录结构

```
manifest.json                 音乐源清单（规范 v1）
requirements.txt              额外 Python 依赖（qqmusic-api-python==0.9.1）
requirements-dev.txt          运行单元测试专用的依赖（pytest、httpx）
fnmusic_qqmusic_source/
├── app.py                    纯标准库 ASGI 入口（/source/v1/* 与 /source/v1/health）
├── service.py                业务实现（搜索/详情/取流/歌词/目录/账号）
├── mapping.py                上游模型 → 规范数据模型的纯映射
└── errors.py                 规范错误码
install.sh / uninstall.sh     安装 / 卸载命令（薄封装 sourcectl.sh）
tools/check_source_contract.py 规范一致性检查脚本
tools/qq_login.py             扫码登录小工具
tests/                        纯映射与服务层单元测试（不访问网络）
LICENSE                       GPL-3.0（依赖 qqmusic-api-python 为 GPL-3.0-or-later）
```

## 许可

[GPL-3.0](LICENSE)。`qqmusic-api-python` 采用 GPL-3.0-or-later，本插件依赖它，
因此同样以 GPL-3.0 发布。主项目 fnmusic-ext 与本插件仅通过进程与 HTTP 边界交互，
不导入本仓库代码。
