#!/usr/bin/env bash
set -uo pipefail
cd /workspace/Project-Dystopia-Core || exit 1

resolve_py() {
  local cand
  for cand in \
    $(find -L /workspace/ComfyUI /workspace/runpod-slim /opt -maxdepth 5 -name python3 -path '*/bin/python3' 2>/dev/null) \
    /usr/local/bin/python3 "$(command -v python3)"; do
    if [ -x "$cand" ] && "$cand" -c "import torch" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  [ -x /usr/local/bin/python3 ] && echo /usr/local/bin/python3 || command -v python3
}

PY=$(resolve_py)
LLM_PY="$PY"

RAW=out/raw
SEL=out/selected
mkdir -p data/stories dist/presets "$RAW" "$SEL" out/rejected out/ref

PLACES="lingerie_shop:ランジェリーショップ
open_locker:仕切りなし更衣室
sokutei:採寸会
sentou:銭湯
menstoi:男子トイレ
massage:マッサージ店
gym:ジム
byouin:触診・検診
shampoo:美容室の洗髪台
elevator:エレベーター
library:図書館
netcafe:ネットカフェ
starbucks:カフェ
petshop:ペットショップ
bukatsu:部活の部室"

hr() { printf '─%.0s' {1..60}; echo; }
pause() { read -rp "Enterで戻る " _; }

pick_framing() {
  echo "カメラ画角（脱・証明写真ロック）:" >&2
  echo "  1) 空間ワイド横長 1152x896（複数人・店舗内装・全身〜膝上）★推奨" >&2
  echo "  2) 2人密着ツーショット縦 896x1152（背後採寸・立ち接触）" >&2
  echo "  3) 全身縦構図 896x1152（頭〜脚・背景鮮明）" >&2
  echo "  4) 局部・隙間クローズアップ 1024x1024" >&2
  read -rp "画角 [1]: " fr; fr=${fr:-1}
  case "$fr" in
    2) echo "two" ;;
    3) echo "tall" ;;
    4) echo "close" ;;
    *) echo "wide" ;;
  esac
}

pick_place() {
  echo "場所を選んでください" >&2
  local i=1
  while IFS=: read -r id name; do
    printf '  %2d) %s\n' "$i" "$name" >&2
    eval "P_$i=$id"; i=$((i+1))
  done <<< "$PLACES"
  echo "  m) 自分で英単語を入力" >&2
  read -rp "番号: " n
  if [ "$n" = "m" ]; then read -rp "英小文字で入力: " id; echo "$id"; return; fi
  eval "echo \$P_$n"
}

pick_block() {
  local list=() f
  while read -r f; do list+=("$f"); done < <(find dist/blocks -name '*.md' 2>/dev/null | sort)
  [ ${#list[@]} -gt 0 ] || { echo ""; return; }
  local i=1
  for f in "${list[@]}"; do
    printf '  %2d) %-30s %s\n' "$i" "$(basename "$f" .md)" "$(head -1 "$f" | sed 's/^# //')" >&2
    eval "B_$i=$f"; i=$((i+1))
  done
  read -rp "番号: " n
  eval "echo \$B_$n"
}

pick_story() {
  local list=() f
  while read -r f; do list+=("$f"); done < <(find data/stories -maxdepth 1 -type f \( -name '*.txt' -o -name '*.md' \) 2>/dev/null | sort)
  [ ${#list[@]} -gt 0 ] || { echo ""; return; }
  local i=1
  for f in "${list[@]}"; do
    printf '  %2d) %s\n' "$i" "$(basename "$f")" >&2
    eval "S_$i=$f"; i=$((i+1))
  done
  read -rp "番号: " n
  eval "echo \$S_$n"
}

pick_raw() {
  local paths=() labels=() f
  while read -r f; do
    [ -n "$f" ] || continue
    paths+=("$SEL/$f"); labels+=("⭐採用済 $f")
  done < <(ls -1 "$SEL" 2>/dev/null | grep -E '^[0-9]{4}\.(png|jpg|jpeg|webp)$' | sort)
  while read -r f; do
    [ -n "$f" ] || continue
    paths+=("$RAW/$f"); labels+=("未選別   $f")
  done < <(ls -1 "$RAW" 2>/dev/null | grep -E '^[0-9]{4}\.(png|jpg|jpeg|webp)$' | sort)

  [ ${#paths[@]} -gt 0 ] || { echo ""; return; }
  local i=1 idx=0
  for idx in "${!paths[@]}"; do
    printf '  %2d) %s\n' "$i" "${labels[$idx]}" >&2
    eval "R_$i=\"${paths[$idx]}\""
    i=$((i+1))
  done
  read -rp "番号: " n
  eval "echo \$R_$n"
}

while true; do
  hr
  echo " Project Dystopia メニュー（本命NSFW実写 ＆ マスク再描画版）"
  hr
  echo " 10) 📱スマホスタジオ起動（Port 8090：指塗りInpaint・日本語直接生成）★最優先"
  echo " 21) ✨日本語1行からその場で直接NSFW静止画を出す（ブロック登録不要）★"
  echo "  2) 登録済みブロックから静止画を出す（画角ロック・1.4xHires対応）"
  echo " 31) 🎯画像をマスク局所NSFW再描画（胸元/股間/下半身を本命Fluxで描き換え）★"
  echo "  3) 画像をノーマスク軽微修正（表情変更・肩紐ズラし / Qwen-Edit）"
  echo "  4) 2〜3人を合成 / 衣装リファレンス合成"
  echo "  5) 動画にする（⚡下書き・高速確認 480p/81f）"
  echo "  6) 動画にする（💎本番・576p/121f）"
  echo "  1) 短い日本語からブロック台帳へ登録  / 11) 長文物語ファイル成形"
  echo "  7) 一覧を見る  /  8) 採用・不採用  /  9) GPU状態"
  echo "  0) 終了"
  read -rp "番号: " c
  case $c in
    10)
      bash scripts/start_smart_gallery.sh
      if [ -n "${RUNPOD_POD_ID:-}" ]; then
        echo "📱 スマホで開くURL: https://${RUNPOD_POD_ID}-8090.proxy.runpod.net"
        echo "   ↑この画面から「日本語直接生成」も「指塗りNSFW局所再描画」もそのまま行えます！"
      else
        echo "📱 RunPod の Connect 画面から HTTP Service [Port 8090] を開いてください"
      fi
      pause ;;
    21)
      echo "やりたいシチュエーション・露出・接触状態を日本語でそのまま入力:"
      read -rp "状況: " raw_sit
      [ -n "$raw_sit" ] || continue
      eng=$("$LLM_PY" scripts/jp_translate.py --mode t2i "$raw_sit") || { pause; continue; }
      fr=$(pick_framing)
      read -rp "枚数 [2]: " n; n=${n:-2}
      read -rp "1.4倍高精細リファイン(Hires)をかける? [y/N]: " hi
      args=(--raw-prompt "$eng" --framing "$fr" --n "$n")
      [ "$hi" = "y" ] && args+=(--hires)
      "$PY" scripts/gen_still.py "${args[@]}"
      pause ;;
    2)
      echo; echo "ブロック:"; b=$(pick_block)
      [ -n "$b" ] || { echo "ブロックがありません"; pause; continue; }
      fr=$(pick_framing)
      read -rp "枚数 [2]: " n; n=${n:-2}
      echo "  1) 💎標準28step高精細  2) 💎28step＋1.4倍Hires超高精細  3) ⚡高速8step構図確認"
      read -rp "品質モード [1]: " sp; sp=${sp:-1}
      args=(--framing "$fr" --n "$n")
      [ "$sp" = "2" ] && args+=(--hires)
      [ "$sp" = "3" ] && args+=(--fast)
      "$PY" scripts/gen_still.py "$b" "${args[@]}"
      pause ;;
    31)
      echo; echo "局所NSFW再描画する元画像（細かい指塗りはPort 8090画面が便利です）:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      echo "  1) 股間・下腹部  2) 胸元  3) 胸＋股間の両方  4) 下半身ワイド（2人接触用）"
      read -rp "描き換え領域 [1]: " ar; ar=${ar:-1}
      preset="groin"
      [ "$ar" = "2" ] && preset="chest"
      [ "$ar" = "3" ] && preset="both"
      [ "$ar" = "4" ] && preset="lower"
      read -rp "その領域をどう描き換える?（日本語OK）: " raw_ins
      [ -n "$raw_ins" ] || continue
      eng=$("$LLM_PY" scripts/jp_translate.py --mode inpaint "$raw_ins") || { pause; continue; }
      "$PY" scripts/inpaint_still.py "$r" "$eng" --preset "$preset" --denoise 0.92
      pause ;;
    3)
      echo; echo "軽微修正する元画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      read -rp "指示（日本語OK 例: 表情を無表情に変えてブラの片側だけ少しずらして）: " raw_ins
      [ -n "$raw_ins" ] || continue
      ins=$("$LLM_PY" scripts/jp_translate.py --mode edit "$raw_ins") || { pause; continue; }
      echo "  1) ⚡爆速4stepで確認  2) 💎高品質20stepで仕上げ"
      read -rp "速度モード [1]: " qm; qm=${qm:-1}
      eargs=()
      [ "$qm" = "2" ] && eargs+=(--hq)
      "$PY" scripts/edit_still.py "$r" "$ins" "${eargs[@]}"
      pause ;;
    4)
      echo; echo "土台画像(image1):"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      read -rp "参照画像のパス（例: out/ref/dress.png）: " ref
      read -rp "どう合成する?（日本語OK）: " raw_ins
      ins=$("$LLM_PY" scripts/jp_translate.py --mode compose "$raw_ins") || { pause; continue; }
      "$PY" scripts/compose_still.py "$r" "$ref" "$ins"
      pause ;;
    5)
      echo; echo "対象画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      read -rp "動き（日本語OK 例: 無表情のままゆっくり呼吸し胸と腰が小刻みに揺れる）: " raw_mo
      mo=$("$LLM_PY" scripts/jp_translate.py --mode motion "$raw_mo") || { pause; continue; }
      bash scripts/provision.sh video || { pause; continue; }
      "$PY" scripts/wan5b_i2v.py "$r" "$mo" --fast --frames 81 --size 480
      pause ;;
    6)
      echo; echo "対象画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      read -rp "動き（日本語OK）: " raw_mo
      mo=$("$LLM_PY" scripts/jp_translate.py --mode motion "$raw_mo") || { pause; continue; }
      bash scripts/provision.sh video || { pause; continue; }
      "$PY" scripts/wan5b_i2v.py "$r" "$mo" --frames 121 --size 576
      pause ;;
    1)
      echo; pid=$(pick_place)
      [ -n "$pid" ] || continue
      read -rp "短い名前（日本語）: " title
      read -rp "状況を1行の日本語で: " sit
      "$LLM_PY" scripts/llm_block.py --place "$pid" --title "$title" "$sit"
      pause ;;
    11)
      sf=$(pick_story)
      [ -n "$sf" ] || { echo "data/stories/ に .txt ファイルがありません"; pause; continue; }
      "$LLM_PY" scripts/ingest_story.py "$sf"
      pause ;;
    7)
      echo "--- ⭐採用済 ---"; ls -1 "$SEL" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(なし)"
      echo "--- 未選別 ---"; ls -1 "$RAW" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(なし)"
      pause ;;
    8)
      ls -1 "$RAW" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(未選別なし)"
      read -rp "採用する番号（空白区切り）: " a
      [ -n "$a" ] && "$PY" scripts/promote.py $a
      read -rp "不採用にする番号: " rj
      [ -n "$rj" ] && "$PY" scripts/promote.py --reject $rj
      pause ;;
    9)
      "$PY" scripts/promote.py --list
      nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader 2>/dev/null || true
      pause ;;
    0) exit 0 ;;
  esac
done
