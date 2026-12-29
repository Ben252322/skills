#!/bin/zsh
# claude-glm-headless.zsh — ~/.zshrc 的 claude-glm 函数在 launchd/headless 下的孪生实现
#（函数体在交互 shell 里，launchd 调不到；协议改动须两处同步）。
# 流程：keys 取自 ~/.zshrc.local（GLM_API_KEYS 数组或 GLM_API_KEY）→ 确保
# 127.0.0.1:$GLM_PROXY_PORT 的 failover 代理在跑（/__health 指纹不符则重启）→
# 生成临时 settings（ANTHROPIC_BASE_URL 指代理 + 模型映射，umask 077 用后即删）→
# 透传全部参数给 `command claude --setting-sources user,project,local --settings <tmp>`。
# 刻意不带 --dangerously-skip-permissions：无人值守批处理的权限由 run-batch.zsh 的
# --permission-mode acceptEdits + 目标仓库 settings.local.json allow/deny 决定
#（auto-issue 设计 §6/§8.5，deny 有红线拼写级拦截）。
set -u

proxy_port="${GLM_PROXY_PORT:-8282}"

[[ -r "$HOME/.zshrc.local" ]] && source "$HOME/.zshrc.local"

keys=()
(( ${+GLM_API_KEYS} )) && keys=("${GLM_API_KEYS[@]}")
if [[ -n "${GLM_API_KEY:-}" && ${keys[(Ie)$GLM_API_KEY]} -eq 0 ]]; then
  keys+=("$GLM_API_KEY")
fi
(( ${#keys[@]} > 0 )) || { print -u2 'claude-glm-headless: no GLM_API_KEYS/GLM_API_KEY after sourcing ~/.zshrc.local.'; exit 3 }

# 确保 failover 代理在跑；配置的 keys 变了（指纹不符）就重启
proxy_script="$HOME/.claude/scripts/claude-glm-proxy.py"
pid_file="$HOME/.cache/claude-glm-proxy.pid"
log_file="$HOME/.cache/claude-glm-proxy.log"
fp="$(printf '%s|' "${keys[@]}" | shasum -a 256 | cut -c1-16)"
health="$(curl -fsS --max-time 2 "http://127.0.0.1:${proxy_port}/__health" 2>/dev/null || true)"
if [[ "${health}" != *"${fp}"* ]]; then
  [[ -f "${proxy_script}" ]] || { print -u2 "claude-glm-headless: missing ${proxy_script}."; exit 3 }
  [[ -s "${pid_file}" ]] && kill "$(cat "${pid_file}" 2>/dev/null)" 2>/dev/null
  sleep 0.3
  mkdir -p "$HOME/.cache"
  : > "${log_file}"
  ( GLM_PROXY_KEYS="${(j:,:)keys}" GLM_PROXY_PORT="${proxy_port}" \
      nohup /usr/bin/python3 "${proxy_script}" >> "${log_file}" 2>&1 & )
  for i in {1..25}; do
    sleep 0.2
    health="$(curl -fsS --max-time 2 "http://127.0.0.1:${proxy_port}/__health" 2>/dev/null || true)"
    [[ "${health}" == *"${fp}"* ]] && break
  done
  [[ "${health}" == *"${fp}"* ]] || { print -u2 "claude-glm-headless: proxy failed to start; check ${log_file}."; exit 3 }
fi

settings="$(umask 077; mktemp "${TMPDIR:-/tmp}/claude-glm-headless.XXXXXX")" || exit 3
if ! GLM_KEY_INPUT="${keys[1]}" GLM_PROXY_PORT_INPUT="$proxy_port" jq -n '
  {
    env: {
      ANTHROPIC_BASE_URL: ("http://127.0.0.1:" + env.GLM_PROXY_PORT_INPUT),
      ANTHROPIC_AUTH_TOKEN: env.GLM_KEY_INPUT,
      NO_PROXY: "127.0.0.1,localhost",
      no_proxy: "127.0.0.1,localhost",
      ANTHROPIC_DEFAULT_OPUS_MODEL: "glm-5.4[1m]",
      ANTHROPIC_DEFAULT_SONNET_MODEL: "glm-5.3-flash[1m]",
      ANTHROPIC_DEFAULT_FABLE_MODEL: "glm-5.4[1m]",
      ANTHROPIC_DEFAULT_HAIKU_MODEL: "glm-5.3-flash[1m]",
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
      API_TIMEOUT_MS: "3000000",
      DISABLE_TELEMETRY: "1"
    }
  }
' > "$settings"; then
  rm -f -- "$settings"
  print -u2 'claude-glm-headless: failed to create the GLM settings.'
  exit 3
fi

command claude --setting-sources user,project,local --settings "$settings" "$@"
rc=$?
rm -f -- "$settings"
exit $rc
