eval "$(env -u HOMEBREW_BREW_FILE -u HOMEBREW_PATH /opt/homebrew/bin/brew shellenv)"
typeset -U path fpath

export EDITOR=nvim
export GIT_EDITOR=nvim
export BUNDLER_EDITOR=nvim
export MANPAGER='less -X'
export HOMEBREW_CASK_OPTS='--appdir=/Applications'
export XDG_CONFIG_HOME="$HOME/.config"
export XDG_DATA_HOME="$HOME/.local/share"
export XDG_CACHE_HOME="$HOME/.cache"
export XDG_STATE_HOME="$HOME/.local/state"
export RIPGREP_CONFIG_PATH="$HOME/.ripgreprc"
export STARSHIP_CONFIG="$HOME/.config/starship.toml"
export EZA_CONFIG_DIR="$XDG_CONFIG_HOME/eza"
export SOURCE_ANNOTATION_DIRECTORIES=spec
export RUBY_CONFIGURE_OPTS="--with-opt-dir=/opt/homebrew/opt/openssl:/opt/homebrew/opt/readline:/opt/homebrew/opt/libyaml:/opt/homebrew/opt/gdbm"
export PKG_CONFIG_PATH=/opt/homebrew/opt/libpq/lib/pkgconfig
export GPG_TTY="$TTY"
export SSH_AUTH_SOCK="$HOME/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock"
export PKB_PATH="$HOME/personal-knowledge-base"
export SURGE_HOME="$HOME/Library/Mobile Documents/iCloud~com~nssurge~inc/Documents"
alias SURGE_HOME='cd "$SURGE_HOME"'
export FZF_DEFAULT_COMMAND='rg --files --hidden --follow --no-ignore-vcs'
export FZF_DEFAULT_OPTS='--height 75% --layout=reverse --border --highlight-line --info=inline-right --ansi --color=bg+:#2e3c64 --color=bg:#1f2335 --color=border:#29a4bd --color=fg:#c0caf5 --color=gutter:#1f2335 --color=header:#ff9e64 --color=hl+:#2ac3de --color=hl:#2ac3de --color=info:#545c7e --color=marker:#ff007c --color=pointer:#ff007c --color=prompt:#2ac3de --color=query:#c0caf5:regular --color=scrollbar:#29a4bd --color=separator:#ff9e64 --color=spinner:#ff007c'
export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
export FZF_ALT_C_COMMAND='fd --type d . --color=never'
export https_proxy=http://127.0.0.1:6152
export http_proxy=http://127.0.0.1:6152
export all_proxy=socks5://127.0.0.1:6153
export NO_PROXY="localhost,127.0.0.1,::1"
export no_proxy="$NO_PROXY"

# Claude Code can miss Rex's OSC 8 and kitty graphics support at startup.
if [[ "${TERM_PROGRAM:-}" == rex ]]; then
  export FORCE_HYPERLINK=${FORCE_HYPERLINK-1}
  export CLAUDE_CODE_FORCE_TERMINAL_IMAGES=${CLAUDE_CODE_FORCE_TERMINAL_IMAGES-1}
  export CLAUDE_CODE_IMAGE_THUMBNAILS=${CLAUDE_CODE_IMAGE_THUMBNAILS-1}
fi

# OrbStack contributes completion paths before the interactive shell runs compinit.
[[ ! -r "$HOME/.orbstack/shell/init.zsh" ]] || source "$HOME/.orbstack/shell/init.zsh"
