# Autodesk Fusion 用プランジラフ

[English README](README.md)

既存の 2D/3D ツールパスを、プランジ荒取り用の **トレース** 工程へ変換する Fusion アドインです。

- リポジトリ: https://github.com/ManufacturingFoundations/fusion-plunge-roughing
- ライセンス: [MIT](LICENSE)
- 作者: 樋口 豊 / [Manufacturing Foundations](https://manufacturingfoundations.com)

## 概要

対応する CAM 工程を選び、前進ステップと逃げを指定すると、短いプランジと逃げの線分からなるトレースを作ります。加工境界は元工程のままです。アドインはポストした経路をサンプリングしてプランジを組み立てます。

## 対応ストラテジー（10）

| ストラテジー | 備考 |
| --- | --- |
| 2D ポケット | 荒取り（仕上げ逃げオプションあり） |
| 2D 輪郭 | 最終深さの切削 |
| 2D 負荷制御 | 水平切削。点が多くなりやすい |
| スロット | 最終深さの水平切削 |
| 3D 負荷制御 | 水平レベル。Z の重ねを整理 |
| 3D 平行 | Z 付きサーフェス経路 |
| スパイラル | Z 付きサーフェス経路 |
| モーフィングスパイラル | Z 付きサーフェス経路 |
| ラジアル | Z 付きサーフェス経路 |
| トレース | 曲線上の各点の Z を追従。アドイン出力（MFPlunge 付き）は編集対象 |

## 対応言語（8）

英語・日本語・ドイツ語・イタリア語・中国語（簡体）・中国語（繁体）・ロシア語・韓国語。

表示は可能な範囲で Fusion の表示言語に合わせます。翻訳の改善は Pull Request や Issue を歓迎します。

## インストール

**Windows** で検証済みです。**macOS は未検証**です。

1. [GitHub Releases](https://github.com/ManufacturingFoundations/fusion-plunge-roughing/releases) から最新の `PlungeRoughing-v*.zip` をダウンロードします。
2. 任意のフォルダへ展開します（Fusion の AddIns 配下など）。
3. Fusion で **ユーティリティ → スクリプトとアドイン → アドイン → 緑の +** から、`PlungeRoughing.manifest` があるフォルダを登録します。
4. **Plunge Roughing** を実行します。製造ワークスペースの **ミリング → 修正** に **プランジ変換** が出ます。

## 基本的な使い方

1. 対応するツールパスがあるセットアップを開きます。
2. **プランジ変換** を起動します。
3. **元の工程** を選びます。
4. **前進ステップ** を設定します（初期値の目安は工具径の約 15%）。
5. **逃げ量** と **逃げ角度**（10〜90°）を設定します。
6. 必要なら **プレドリル工程**（食い込みから引く穴）と **切り始めを素材の外まで延長** を指定します。
7. OK でトレースを作成します。設定は `MFPlunge` 属性に残り、元工程は抑制されます。

あとから直すときは、プランジのトレースを選んで **プランジを編集**（またはマーキングメニュー）を使います。

## 留意事項

- 変換後に前進ステップ、逃げ、プレドリルなどの設定を変えるときは、手動で作り直さず、アドインの **プランジを編集** を使ってください。
- プランジ工程を手動で削除したときは、デザインワークスペースに残る `Plunge_...` スケッチも削除してください。残ったままだと、ドキュメントを開くのが重くなります。

## ビデオチュートリアル

（ここに YouTube URL を後から差し込みます。）

プレースホルダ: `https://www.youtube.com/watch?v=VIDEO_ID`

## サンプルファイル

[`samples/README.md`](samples/README.md) を参照してください。練習用の `.f3d` は `samples/` に置く予定です。

## 安全上の免責

実機で量産する前に、必ず Fusion のシミュレーションと、ドライランまたは低送りの試削りで確認してください。

本ソフトは MIT ライセンスの **無保証** です。加工の安全は利用者の責任です。

## 不具合報告

[GitHub Issues](https://github.com/ManufacturingFoundations/fusion-plunge-roughing/issues) に、次を添えて報告してください。

- OS と Fusion のバージョン
- 元ストラテジーと主な設定（前進ステップ、逃げ、プレドリル、切り始め延長）
- 起きたこと
- 可能なら `.f3d` と、テキストコマンド／アドインのログ

Issue テンプレートは `.github/ISSUE_TEMPLATE/` にあります。

## 問い合わせ

- Web: https://manufacturingfoundations.com
- GitHub: https://github.com/ManufacturingFoundations/fusion-plunge-roughing
