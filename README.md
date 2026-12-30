<!--
######################################################################################################################################################
# ファイル   : README.md
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
-->

## ネットワーク図

<img src="diagrams/Gamer-Iris_home_infra.drawio.svg" width="800" alt="ホームインフラのネットワーク構成">

[![確認試験](../../actions/workflows/confirmation-production.yml/badge.svg?branch=main)](../../blob/test-result/confirmation-test-result.csv)

## この資材で行うこと

レビュー済みの資材と設定から、Ansibleで物理機を構築し、Argo CDでアプリを配備します。

[点検](docs/operations.md#定期的な安全確認)で公開できる問題だけをIssueにし、Linux・Windows共通のAI受付で扱います。<br>
修正を取り込むかは利用者が決めます。

| 手順書 | 内容 |
|---|---|
| [構築](docs/setup.md) | OSと鍵、MariaDBとphpMyAdmin、Cloudflare Tunnelの公開 |
| [Minecraft](docs/minecraft.md) | plugin、管理者、BlueMap 2件、ルーター、入場確認 |
| [運用](docs/operations.md) | 退避・復元、パスワード、更新、監視（Grafana・Prometheus・Alertmanager） |

[週次の提案PR](docs/operations.md#資材と固定版を更新する)を確認してmainに取り込み、管理ユーザーが`setup.sh upgrade`で反映します。

## 実行順序

- 利用者が鍵を発行して設定を記入し、削除・公開を承認します。
- 作業者は[OS準備・資材取得](docs/setup.md#proc-1)後、下表の順に進め、[確認試験](docs/operations.md#確認試験の記録)を行います。
- proxmox中にpve-06へ公開鍵1行を登録し、完了後に作業PCの1か所に[接続鍵を回収](docs/setup.md#接続鍵の保存と引き継ぎ)します。
- 鍵はサーバー別に分け、再構築でも同じ保存先を使います。

| 場所・ユーザー | 入口 | 完了条件 |
|---|---|---|
| pve-01のroot | `bash /root/Linux/platforms/setup/setup.sh proxmox` | 物理6台の共通設定、3台のクラスタ・Ceph、VM 3台、鍵と設定の引き継ぎ |
| ubuntu-101の管理ユーザー | `~/Linux/platforms/setup/setup.sh all` | Kubernetes、Rook接続、Git登録、再起動後の再開、全アプリの配置 |
| 同上 | `~/Linux/platforms/setup/setup.sh apps` | DBと管理者、Minecraftの通常・資源dimension、公開前の照合 |
| 同上 | `~/Linux/platforms/setup/setup.sh operations` | TrueNASの既存SMB共有への暗号化退避、隔離復元検査、版の提案用PATの登録、定期運用 |
| 同上 | `~/Linux/platforms/setup/setup.sh publish-rehearsal` | 公開直前までの練習に成功し、Cloudflareは停止したまま |
| 同上 | `~/Linux/platforms/setup/setup.sh publish` | 復元検査と承認後、有効なWebとゲームを公開。<br>ゲームの外部到達は[別回線で確認](docs/setup.md#tunnel-open) |

[ルーターの転送3件](docs/minecraft.md#ルーターでの公開準備)は初回だけ登録し、外部通信はVMで開閉します。

## 変更しない対象

- 物理6台に共通設定とTailscaleを適用し、クラスタ・Ceph・VMはpve-01〜pve-03だけに作ります。
- pve-04〜pve-06は共通設定のみで、pve-06はRaspberry Pi 5のUbuntuです。
- 構成図、TrueNAS-401とwindows-501のVM・管理設定・既存データは変更しません。
- TrueNASの退避先は既存SMB共有内の専用フォルダに限り、音楽共有は読み取り専用です。
- データ削除とpve-04・pve-05の再起動では作業者が表示対象を確認します。
- 管理下Podの一時領域、月次検査の後始末、`backup.auto_prune`の保管数超過分は事前承認に限ります。

## 構築完了の判断

- 各入口の成功と管理者ログイン、[Homepageの初期カード](docs/operations.md#表示を変える)、Grafanaの表示を確認します。<br>
  音楽利用時はNavidromeの再生も確認します。
- MinecraftのJava・BedrockはLAN内と別回線で[確認試験](docs/minecraft.md#利用開始の確認)を行います。
- 資材の検査とは別に、作業者が[確認試験の結果](../../blob/test-result/confirmation-test-result.csv)で項目ごとの合否と最終試験日時を確認します。
- [一般公開](docs/setup.md#公開アプリの保護)はHomepage、BlueMap 2件、Minecraftと、音楽利用時のNavidromeだけです。<br>
  公開までCloudflare Tunnelは0台に保ちます。
- 管理10件はAccess、Homepage設定はさらに専用パスワードで保護し、管理画面の転送とDBの公開は禁止します。

## 記録と停止時の扱い

- 秘密は`platforms/settings/settings_secret.yml`だけに記入し、権限を600にします。
- Git、画面、報告、コマンドの引数に秘密を載せません。
- 失敗時は処理名と所有者限定の記録を確認し、同じ入口を再実行します。
- 完了印・保守の印は手で消さず、復元検査用データは[削除条件](docs/operations.md#proc-6)に従います。

## コミットコメントのルール

自動更新も`種類(対象): 変更内容`の形で書く。

| 種類 | 使う場面 | 例 |
|---|---|---|
| `feat` | 機能・設定・コンテンツの追加 | `feat(minecraft): server2にBlueMapを追加` |
| `fix` | 不具合・誤りの修正 | `fix(coredns): 家庭内の名前解決ができない問題を修正` |
| `chore` | 版の更新、日常の保守 | `chore(k8s): Kubernetesの固定版を更新` |
| `docs` | README・手順書の変更 | `docs(setup): バックアップの復元手順を追記` |
| `refactor` | 動作を変えない整理 | `refactor(ansible): 重複した処理を整理` |
| `revert` | 変更の取り消し | `revert: Homepageの更新を取り消し` |

- 個別に戻せるよう1コミット1変更とし、1行目は日本語で50文字以内を目安に書く。
- 全体の変更では対象を省く。
- 対象の例は`k8s`、`ansible`、`minecraft`、`greetmate`、`homepage`など。
- `mariadb`、`monitoring`、`coredns`、`secrets`、`setup`も使う。
- 理由や戻し方が必要なときは、1行空けて本文に書く。
- 誰でも読めるため、パスワード・token・メールアドレス・プレイヤー名は書かない。
- 最初の登録は `feat: 新規作成` とする。

本文を付ける例:

```
fix(mariadb): 起動直後に接続できない問題を修正

起動が終わる前にMinecraftが接続していたため、準備完了の確認を追加。
戻すときは、このコミットをrevertして同期する。
```

## 資材のコメントのルール

コメントも手順書も1行60字までとし、目的は1行に1つ、説明は2行までとする。<br>
引数や戻り値などの注釈は行数に含めない。

- 手順書の説明文も続けて2行までとし、それ以上は手順、箇条書き、表に分ける。
- 手順書には版の番号を書かず、使う版の台帳を示す。

| 共通の決まり | 書き方 |
|---|---|
| 内容 | 処理で分かること、修正の経緯、日付、担当、秘密の値、実在の個人情報は書かない |
| 更新 | 処理と一緒にコメントを直し、決まったヘッダーは変えない |
| 用語と文末 | 「フォルダ」「サーバー」「ユーザー」を使い、「〜する。」など常体に句点を付ける |
| 字下げ | 半角空白でPython・Java・PowerShell・バッチは4字、ほかは2字 |
| 続きの行 | かっこに合わせず1段下げ、埋め込みもファイルの単位にそろえる |

| 種類 | 書き方 |
|---|---|
| Python・シェル | 字下げ込み150桁の罫線で名前・種別と説明を囲む |
| YAML・PowerShell | `#` の後に見出しか説明を書く |
| JavaScript | 関数の直前に `// 送信前に画像の付加情報を除去する。` |
| Java | Javadocに句点なしで要約を書く |
| HTML・CSS | `<!-- 表示設定の編集画面 -->`、`/* 背景の位置を指定する。 */` |

`python3 platforms/setup/validate/validate_comments.py`で検査する。<br>
PRでも自動で検査する。

## 運用の参照先

| 目的 | 参照先 |
|---|---|
| バックアップと復元 | [外部バックアップ](docs/operations.md#proc-6) |
| OS更新と再起動後の再開 | [OSを更新する](docs/operations.md#proc-11) |
| 認証情報の変更 | [パスワードを変更する](docs/operations.md#proc-13) |
| 設定・通知先の変更 | [通常の設定を変更する](docs/operations.md#通常の設定を変更する) |
| Minecraftの保守 | [Minecraftの保守](docs/operations.md#proc-7) |
| 安全確認とAIの運用 | [点検、期限、Issueと判断](docs/operations.md#定期的な安全確認) |
| ログ・通知・障害対応 | [状態と通知](docs/operations.md#proc-8) |

`all`は初回・再構築、`update`は構築済みnodeの順次更新に使い、通常の変更は目的別の入口を選びます。

## 実装の参照先

- 入口は`platforms/setup/setup.sh`、構築順は`orchestrate.py`です。
- 物理機は`proxmox.py`、初期設定は`apps.py`、運用は`operations.py`です。
- 固定版は`platforms/settings/versions.lock.json`で確認します。
- 設定の説明は同じ場所の`settings_secret_template.yml`にあります。
- [検査方法](docs/operations.md#proc-10)は運用手順にあります。
- TrueNAS-401の未読の通知メールをDiscordへ送れます。<br>
  [通知メールを転送する](docs/setup.md#通知メールを転送する)で`appNotice.csv`と`appNotice.gs`を登録します。

| フォルダ | 役割 | 新しい資材を加えるとき |
|---|---|---|
| `.config` | Ansible・YAMLの検査設定 | 対応する検査の設定へ追加 |
| `.github` | GitHubの更新設定・Actions | 実行する自動処理は`workflows`へ |
| `diagrams` | 構成図と出力画像 | 既存の図の管理方法に合わせる |
| `docs` | 構築・ゲーム・運用の手順 | 対応する既存文書へ追記 |
| `platforms` | 構築・配備・運用の資材 | 下の担当フォルダへ配置 |
| `platforms/applications` | Java開発のソース（Minecraftのplugin） | minecraft/greetmateに置き、Java開発以外の資材を置かない |
| `platforms/kubernetes/apps/homepage/site` | Homepageの処理・画面・画像・書体 | serverにサーバー処理、webに画面、imagesに背景とロゴ、fontsに書体とライセンスを置く |
| `platforms/appnotice` | 通知の送信処理と定義 | 通知の種類に応じて追加 |
| `platforms/settings` | 環境全体の入力のひな型・版台帳・復元先の版 | 全体で使う設定だけを置き、アプリ専用の設定は各アプリへ置く |
| `platforms/kubernetes` | 配備の3段階（1はnamespace・storage、2は基盤chart、3はアプリ） | 直下はargo-cd-apps-deployment1〜3.ymlだけにする |
| `platforms/kubernetes/apps` | アプリごとのmanifestとsetup用設定 | Argo CDが読む定義は直下、読ませない値や状態は用途別の下のフォルダに置く |
| `platforms/kubernetes/apps/argo-cd` | setupがHelmへ渡すArgo CDの値 | setup.shだけが適用し、このフォルダの直下に置く |
| `platforms/kubernetes/apps/calico` | setupが適用するCalicoの資源設定 | setup.shだけが適用し、このフォルダの直下に置く |
| `platforms/kubernetes/apps/kube-proxy` | setupが適用するkube-proxyの資源設定 | setup.shだけが適用し、このフォルダの直下に置く |
| `platforms/kubernetes/apps/rook-ceph` | setupが適用するCeph CSIの設定とRookスクリプトの版 | setup.shだけが適用し、このフォルダの直下に置く |
| `platforms/kubernetes/apps/metallb/helm` | setupがHelmへ渡す設定値 | Argo CDが読む親の直下に値を置かない |
| `platforms/kubernetes/apps/cloudflare/monitor` | setupが更新しActionsが読む監視状態 | Argo CDが読む親の直下に状態JSONを置かない |
| `platforms/kubernetes/apps/homepage/settings` | Homepageの表示・公開経路の設定 | アプリ専用の入力を置き、親の直下には生成したmanifestだけを置く |
| `platforms/kubernetes/apps/minecraft/settings` | Minecraftのjarの版と表示の設定 | 入力は`minecraft-jars.lock.json`（版は全体の台帳から同期）<br>生成したConfigMapは親の`minecraft-jar-lock.yml` |
| `platforms/scripts` | 趣向用の`slloop.sh` | 構築・保守は`platforms/setup/setup.sh`を使う |
| `platforms/setup` | 直下は`setup.sh`と各入口の本体、Ansible用の資材だけ | 内部処理は担当フォルダへ |
| `platforms/setup/group_vars` | Ansibleの対象群の変数 | 対応する群へ追加 |
| `platforms/setup/roles` | Ansibleの役割別処理 | 合う役割を選び、`tasks`・`templates`などへ配置 |
| `platforms/setup/lib` | Shell入口・Ansible呼出しの補助 | Pythonの内部実装は担当機能へ |
| `platforms/setup/tools` | PCの入口と既存の配備補助 | 内部Pythonは担当機能へ |
| `platforms/setup/core` | 複数機能で共用する実行・排他・記録 | 複数機能で使う処理だけ追加 |
| `platforms/setup/bootstrap` | `bootstrap.sh`と構築の事前確認 | 構築に必要な処理を追加 |
| `platforms/setup/teardown` | `host_baseline.py`での構築前の記録と解体 | 解体の安全確認も一緒に追加 |
| `platforms/setup/backup` | 共通の退避・保存・復元 | ゲーム専用の制御は`game`へ |
| `platforms/setup/game` | ゲームごとの設定・制御・退避など | ゲーム名のフォルダを作って置く |
| `platforms/setup/network` | 公開・到達確認・時限停止 | 共通の通信処理を追加 |
| `platforms/setup/security` | 認証・秘密・防御・隔離 | 権限と失敗時の保護も確認 |
| `platforms/setup/maintenance` | 更新・設定変更・状態確認・定期実行 | 担当する運用処理へ追加 |
| `platforms/setup/confirmation` | 確認試験の実行・照合・後片付け | 試験の役割（全体の実行、外部、ゲーム、復元、設定）のフォルダに置く |
| `platforms/setup/validate` | 静的検査の入口 | 単体検査は下の担当機能へ |
| `platforms/setup/validate/core` | 共通処理の検査 | `core`の実装に対応させる |
| `platforms/setup/validate/bootstrap` | 構築と少数の解体検査 | 構築・解体の実装に対応させる |
| `platforms/setup/validate/backup` | 共通の退避・復元の検査 | `backup`の実装に対応させる |
| `platforms/setup/validate/game` | ゲームごとの検査 | 実装と同じゲーム名のフォルダに置く |
| `platforms/setup/validate/network` | 公開・通信の検査 | `network`の実装に対応させる |
| `platforms/setup/validate/security` | 認証・防御の検査 | `security`の実装に対応させる |
| `platforms/setup/validate/maintenance` | 更新・定期運用の検査 | `maintenance`の実装に対応させる |
| `platforms/setup/validate/confirmation` | 確認試験の道具自体の検査 | 試験の役割（全体の実行、外部、ゲーム、復元、設定）のフォルダに置く |
| `platforms/setup/validate/crosscutting` | 文書・書式・配置などの横断検査 | 既存の検査へ追加 |
| `platforms/setup/versions` | 版の提案・適用・検証 | 版の更新に関する部品を置く |
| `platforms/setup/validate/versions` | 版の提案・適用・検証 | 版の更新に関する部品を置く |
