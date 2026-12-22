# fukugen zsh hook: after a crash or reboot, offer to bring back what a VS Code terminal was running.
# It never runs anything by itself. The saved command is placed on your prompt; press Enter to run it,
# or clear the line to skip. Offers expire after 12 hours and each saved command is offered only once.
#   dresume   offer the saved command for the current folder now (for terminals that were already open)

_fukugen_pick() {
  emulate -L zsh
  zmodload zsh/datetime zsh/stat 2>/dev/null
  local dir="${FUKUGEN_STATE:-$HOME/.local/state/fukugen}"
  local file="$dir/vscode-resume.txt"
  [[ -r $file ]] || return 1
  local -a st; zstat -A st +mtime -- $file 2>/dev/null || return 1
  (( EPOCHSECONDS - st[1] < 43200 )) || return 1
  local id run cwd cmd
  while IFS=$'\t' read -r id run cwd cmd; do
    [[ $cwd == $PWD && -n $cmd ]] || continue
    mkdir -p -- "$dir/vscode-resume.claimed" 2>/dev/null
    if mkdir -- "$dir/vscode-resume.claimed/$id" 2>/dev/null; then   # atomic claim: first terminal wins
      print -r -- "$cmd"
      return 0
    fi
  done < $file
  return 1
}

dresume() {
  local c; c="$(_fukugen_pick)" && print -z -- "$c" || print -u2 "fukugen: nothing saved for $PWD"
}

if [[ -o interactive && $TERM_PROGRAM == vscode && -z $_FUKUGEN_OFFERED ]]; then
  export _FUKUGEN_OFFERED=1
  if _fukugen_cmd="$(_fukugen_pick)"; then
    print -z -- "$_fukugen_cmd"
  else
    # The restore may still be writing the file when this terminal starts: look again at the next few prompts.
    zmodload zsh/datetime 2>/dev/null
    _FUKUGEN_BORN=$EPOCHSECONDS
    autoload -Uz add-zsh-hook
    _fukugen_late() {
      if (( EPOCHSECONDS - _FUKUGEN_BORN > 180 )); then
        add-zsh-hook -d precmd _fukugen_late; return
      fi
      local c; c="$(_fukugen_pick)" && { print -z -- "$c"; add-zsh-hook -d precmd _fukugen_late; }
    }
    add-zsh-hook precmd _fukugen_late
  fi
  unset _fukugen_cmd
fi

# Short name for the CLI. `fg` is also the shell's job-control builtin, so only fukugen's subcommands go to fukugen.
fg() {
  case $1 in
    save|restore|list|status|resume|discard) fukugen "$@" ;;
    *) builtin fg "$@" ;;
  esac
}
