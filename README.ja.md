<sub>🌐 <a href="README.md">中文</a> · <a href="README.en.md">English</a> · <b>日本語</b></sub>

<div align="center">

# Partner Skill（搭子.skill）

> Claude Code と Codex のマルチモデル協働ワークフロー ＋ 無料オープンソース Bark モバイル通知。

[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-partner--skill-blueviolet)](SKILL.md)
[![Version: 2.1.0](https://img.shields.io/badge/version-2.1.0-ef6f4f)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**計画・UI 仕上げ・最終レビューは Claude Code、実装・検証・修正は Codex。v2.1.0 では有料ソフト不要の無料 Bark 通知を追加し、完了・エラー・承認待ちを iPhone / Apple Watch へ即座に届けます。**

</div>

---

## ワンラインインストール

```bash
npx skills add LearnPrompt/partner-skill -g
```

## 使い方（一言で開始）

- **マルチモデル協働**：`Partner: Claude plans, Codex implements, same-session review, then receipt.`（初回は `搭子，配置` でローカル設定 UI を起動）
- **無料 Bark 通知のセットアップ**：無料の iOS アプリ [Bark](https://github.com/Finb/Bark) を入れ、一言送るだけ：

```text
搭子，接通知，我的 Bark 地址是 https://api.day.app/YOUR_KEY（完了・エラー・承認待ちのみ通知、23:00-08:30 はおやすみモード、テスト通知を 1 件送信）
```

### 無料 Bark モジュール（v2.1.0）の特徴

- **Python 3 標準ライブラリのみ・外部依存ゼロ**：Claude Code（`Stop` / `StopFailure` / `PermissionRequest`）と Codex（`notify`、既存設定は上書きしません）へ自動バックアップ付きで安全に接続。
- **実運用向けの安全設計**：API キー自動マスク、連打防止レート制限、おやすみ時間サイレント配信、3 回リトライ＋再送キュー、`--uninstall` によるクリーンな削除に対応。詳細は [references/bark-notify.md](references/bark-notify.md) を参照。
- **無料オープンソースの macOS ノッチ連携（任意）**：MIT ライセンスの [CodeIsland](https://github.com/wxtsky/CodeIsland) と併用できます。

## 検証コマンド

```bash
bash scripts/check-skill-repo.sh .
python3 -m unittest discover -s tests
```

## License

MIT — see [LICENSE](LICENSE).
