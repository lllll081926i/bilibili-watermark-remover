# 哔哩哔哩漫画去水印（Python / uv）

水印特性（按实际产品）：

- **样式唯一**
- **只出现在右下角**（位置可轻微偏移）
- 按**同尺寸**分组生成黑/白背景；无纯色页时用统计/印章补全
- 页码保护：多页中位数 + alpha 掩膜，只改水印像素

## 安装

```bash
cd bilibili-watermark-remover
uv sync
uv run bili-wm --help
```

## Windows 菜单脚本（推荐）

项目根目录：`bili-wm.ps1`

```powershell
cd bilibili-watermark-remover
.\bili-wm.ps1

# 直接去水印
.\bili-wm.ps1 -MangaDir "D:\漫画\疯狂山脉" -Action remove
```

| 点 | 说明 |
|----|------|
| 路径引号 | 支持粘贴 `"D:\path\带 空格"` 或 `'...'` |
| **默认输出** | **输入文件夹同级的 `output\`**（例：`D:\漫画\疯狂山脉` → `D:\漫画\output`） |
| 进度条 | `uv run bili-wm` 的 rich 进度（类 tqdm） |
| 菜单 | 统计 / 背景 / JPG·PNG 去水印 / 强制重建 / 打开输出与 review |

若无法运行脚本：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## 命令行使用

```bash
# 默认 JPG、4 线程、背景缓存；输出建议用输入同级 output
uv run bili-wm remove "D:/path/to/漫画目录" -o "D:/path/to/output"

# PNG
uv run bili-wm remove "D:/path/to/漫画目录" -o "D:/path/to/output" -f png

# 强制重生成背景
uv run bili-wm remove "D:/path/to/漫画目录" -o "D:/path/to/output" --force-bg

uv run bili-wm info "D:/path/to/漫画目录"
uv run bili-wm gen-bg "D:/path/to/漫画目录" -o .          # 复用缓存
uv run bili-wm gen-bg "D:/path/to/漫画目录" -o . --force
```

### 输出结构

```
<输入同级>/output/
  漫画名/...
  review/
    report.txt
    report.json
    images/       # 可疑页结果
    originals/    # 对应原图
背景水印图/         # 在项目目录（bg-base），可缓存复用
  漫画名宽x高/
    black.png  white.png  stamp.npz
```

### 常用参数

| 参数 | 说明 | 默认 |
|------|------|------|
| `-o` | 输出目录 | 脚本里默认同级 `output` |
| `-f jpeg\|png` | 格式 | `jpeg` |
| `-j` | 线程数 | `4` |
| `--auto-bg/--no-auto-bg` | 自动背景 | 开 |
| `--force-bg` | 忽略背景缓存 | 关 |
| `--review-dir` | 复核目录 | `<output>/review` |
| `--residual-threshold` | 一致性残差阈值 | `18` |

## 原理摘要

```
out = in * alpha + watermark * (1 - alpha)
in  = (out - black_out) / ((white_out - black_out) / 255) + black_in
```

质量自检：用 restored 正向重叠加与原图比 mask 区误差，过大进 `review/`。

## 免责声明

仅供学习研究，风险自负。
