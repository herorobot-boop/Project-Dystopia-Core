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

pick_preset() {
  local list=() f
  while read -r f; do list+=("$f"); done < <(find dist/presets -name '*.tsv' 2>/dev/null | sort)
  [ ${#list[@]} -gt 0 ] || { echo ""; return; }
  echo "  0) 日本語（または英語）で自由にダメ出し・変更指示を書く ★おすすめ" >&2
  local i=1
  for f in "${list[@]}"; do
    printf '  %2d) %s の物語プリセットを使う\n' "$i" "$(basename "$f" .tsv)" >&2
    eval "PR_$i=$f"; i=$((i+1))
  done
  read -rp "番号 [0]: " n
  n=${n:-0}
  [ "$n" = "0" ] && { echo ""; return; }
  eval "echo \$PR_$n"
}

pick_raw() {
  local paths=() labels=() f
  while read -r f; do
    [ -n "$f" ] || continue
    paths+=("$SEL/$f")
    labels+=("⭐採用済 $f")
  done < <(ls -1 "$SEL" 2>/dev/null | grep -E '^[0-9]{4}\.(png|jpg|jpeg|webp)$' | sort)
  while read -r f; do
    [ -n "$f" ] || continue
    paths+=("$RAW/$f")
    labels+=("未選別   $f")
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
  echo " Project Dystopia メニュー（3段階オンデマンド最速版）"
  hr
  echo "  1) 短い日本語1行からシチュエーション登録 [初回のみLLM取得]"
  echo " 11) 長文物語ファイル（data/stories/）を選んで4段階成形 ★ [初回のみLLM取得]"
  echo "  2) 静止画を出す（土台生成：⚡8step高速 / 💎28step標準）"
  echo "  3) 画像をダメ出し修正 / 差分編集（⚡4step爆速 / 💎20step高品質）★"
  echo "  4) 2〜3人を合成 / 衣装リファレンス合成（⚡6step爆速 / 💎24step）"
  echo "  5) 動画にする（⚡下書き・高速確認 480p/81f）[初回のみ動画モデル取得]"
  echo "  6) 動画にする（💎本番・121f）[初回のみ動画モデル取得]"
  echo "  7) 一覧を見る"
  echo "  8) 採用 / 不採用"
  echo "  9) 状態（GPU・件数）"
  echo " 10) スマホで見る（Port 8090 ギャラリー起動）"
  echo "  0) 終了"
  read -rp "番号: " c
  case $c in
    1)
      echo; pid=$(pick_place)
      [ -n "$pid" ] || continue
      read -rp "短い名前（日本語）: " title
      read -rp "状況を1行の日本語で: " sit
      echo; echo "生成中..."
      "$LLM_PY" scripts/llm_block.py --place "$pid" --title "$title" "$sit"
      pause ;;
    11)
      echo; echo "data/stories/ 内の物語ファイル:"
      sf=$(pick_story)
      [ -n "$sf" ] || { echo "data/stories/ に .txt ファイルがありません"; pause; continue; }
      "$LLM_PY" scripts/ingest_story.py "$sf"
      pause ;;
    2)
      echo; echo "ブロック:"; b=$(pick_block)
      [ -n "$b" ] || { echo "ブロックがありません。先に1)または11)を実行してください"; pause; continue; }
      read -rp "枚数 [3]: " n; n=${n:-3}
      read -rp "最初から露出強めにする? [y/N]: " nd
      echo "  1) ⚡高速8stepで構図ガチャ  2) 💎標準28stepで高精細"
      read -rp "速度モード [1]: " sp; sp=${sp:-1}
      args=(--n "$n")
      [ "$nd" = "y" ] && args+=(--unlock --nude 0.9)
      [ "$sp" = "1" ] && args+=(--fast)
      "$PY" scripts/gen_still.py "$b" "${args[@]}"
      pause ;;
    3)
      echo; echo "修正・差分編集する元画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      pr=$(pick_preset)
      if [ -n "$pr" ]; then
        e1=$(sed -n '1p' "$pr")
        e2=$(sed -n '2p' "$pr")
        echo "  1) 段階1（ズラし・密着）: $e1"
        echo "  2) 段階2（フィニッシュ）: $e2"
        read -rp "どちらを使う? [1/2]: " stg
        [ "$stg" = "2" ] && ins="$e2" || ins="$e1"
      else
        echo "どこをどう直したいですか？（日本語OK・英語入力ならLLM不要で即時実行）"
        echo "例: 背景と服はそのままで、表情を無表情に変えて片側だけずらして"
        read -rp "指示: " raw_ins
        if [ -n "$raw_ins" ]; then
          ins=$("$LLM_PY" scripts/jp_translate.py --mode edit "$raw_ins") || { pause; continue; }
        else
          ins=""
        fi
      fi
      echo "  1) 着衣を維持して指定箇所だけ修正  2) 服を全部外す（remove-clothes LoRA）"
      read -rp "衣装モード [1]: " m; m=${m:-1}
      echo "  1) ⚡爆速4stepで確認  2) 💎高品質20stepで仕上げ"
      read -rp "速度モード [1]: " qm; qm=${qm:-1}
      eargs=()
      [ "$m" = "2" ] && eargs+=(--lora)
      [ "$qm" = "2" ] && eargs+=(--hq)
      "$PY" scripts/edit_still.py "$r" "$ins" "${eargs[@]}"
      pause ;;
    4)
      echo; echo "土台画像(image1):"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      read -rp "参照画像のパス（例: out/ref/dress.png）: " ref
      read -rp "どう合成する?（日本語OK 例: 2枚目の衣装を1枚目の女性に着せて）: " raw_ins
      ins=$("$LLM_PY" scripts/jp_translate.py --mode compose "$raw_ins") || { pause; continue; }
      echo "  1) ⚡爆速6stepで確認  2) 💎高品質24stepで仕上げ"
      read -rp "速度モード [1]: " qm; qm=${qm:-1}
      cargs=()
      [ "$qm" = "2" ] && cargs+=(--hq)
      "$PY" scripts/compose_still.py "$r" "$ref" "$ins" "${cargs[@]}"
      pause ;;
    5)
      echo; echo "対象画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      pr=$(pick_preset)
      if [ -n "$pr" ]; then
        mo=$(sed -n '3p' "$pr"); echo "使用モーション: $mo"
      else
        read -rp "動き（日本語OK 例: ゆっくり呼吸しながら胸が弾んで揺れる）: " raw_mo
        mo=$("$LLM_PY" scripts/jp_translate.py --mode motion "$raw_mo") || { pause; continue; }
      fi
      bash scripts/provision.sh video || { pause; continue; }
      "$PY" scripts/wan5b_i2v.py "$r" "$mo" --fast --frames 81 --size 480
      pause ;;
    6)
      echo; echo "対象画像:"; r=$(pick_raw)
      [ -n "$r" ] || { echo "画像がありません"; pause; continue; }
      pr=$(pick_preset)
      if [ -n "$pr" ]; then
        mo=$(sed -n '3p' "$pr"); echo "使用モーション: $mo"
      else
        read -rp "動き（日本語OK 例: ゆっくり呼吸しながら胸が弾んで揺れる）: " raw_mo
        mo=$("$LLM_PY" scripts/jp_translate.py --mode motion "$raw_mo") || { pause; continue; }
      fi
      echo "  1) 標準 576p（24GB VRAM安定・推奨）  2) 高精細 720p"
      read -rp "解像度 [1]: " sz; sz=${sz:-1}
      vsize=576; [ "$sz" = "2" ] && vsize=720
      bash scripts/provision.sh video || { pause; continue; }
      "$PY" scripts/wan5b_i2v.py "$r" "$mo" --frames 121 --size "$vsize"
      pause ;;
    7)
      echo; echo "--- ブロック ---"
      for f in $(find dist/blocks -name '*.md' 2>/dev/null | sort); do
        printf '%-34s %s\n' "$(basename "$f" .md)" "$(head -1 "$f" | sed 's/^# //')"
      done
      echo "--- ⭐採用済 (out/selected) ---"; ls -1 "$SEL" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(なし)"
      echo "--- 未選別 (out/raw) ---"; ls -1 "$RAW" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(なし)"
      pause ;;
    8)
      echo; ls -1 "$RAW" 2>/dev/null | grep -E '^[0-9]{4}\.' || echo "(未選別なし)"
      read -rp "採用する番号（空白区切り）: " a
      [ -n "$a" ] && "$PY" scripts/promote.py $a
      read -rp "不採用にする番号（空白区切り・空でも可）: " rj
      [ -n "$rj" ] && "$PY" scripts/promote.py --reject $rj
      pause ;;
    9)
      "$PY" scripts/promote.py --list
      nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader 2>/dev/null \
        || "$PY" -c 'import torch;f,t=torch.cuda.mem_get_info();print("free",f//1048576,"MB")'
      pause ;;
    10)
      bash scripts/start_smart_gallery.sh
      if [ -n "${RUNPOD_POD_ID:-}" ]; then
        echo "📱 スマホで開くURL: https://${RUNPOD_POD_ID}-8090.proxy.runpod.net"
      else
        echo "📱 RunPod の Connect 画面から HTTP Service [Port 8090] を開いてください"
      fi
      pause ;;
    0) exit 0 ;;
  esac
done
