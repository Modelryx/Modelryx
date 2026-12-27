#!/usr/bin/env sh
# Usage: install-linux.sh [--allowed-origins 'https://pdm.example.com,http://localhost:5173']
set -eu

allowed_origins=""
while [ $# -gt 0 ]; do
  case "$1" in
    --allowed-origins) allowed_origins="${2:?--allowed-origins needs a value}"; shift 2 ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
done
# As a JSON list. Only plain web addresses are accepted, so nothing needs escaping.
origins_json=""
for origin in $(printf '%s' "$allowed_origins" | tr ',' ' '); do
  if ! printf '%s\n' "$origin" | grep -Eq '^https?://[A-Za-z0-9._-]+(:[0-9]+)?/?$'; then
    printf 'Not a web address such as https://pdm.example.com: %s\n' "$origin" >&2
    exit 2
  fi
  origins_json="$origins_json${origins_json:+, }\"${origin%/}\""
done

install_root="${XDG_DATA_HOME:-$HOME/.local/share}/modelryx/local-cad-agent"
config_root="${XDG_CONFIG_HOME:-$HOME/.config}/Modelryx/LocalCadAgent"
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$install_root/app/preprocessors" "$config_root" "$HOME/.local/share/applications"
# A running agent would keep its old settings, and its file cannot be written to.
was_running=false
if pkill -f "^$install_root/app/Modelryx.LocalCad.Agent" 2>/dev/null; then
  was_running=true
  rm -f "$install_root/app/Modelryx.LocalCad.Agent"
fi
prebuilt="$project_dir/artifacts/linux-x64/Modelryx.LocalCad.Agent"
if [ -f "$prebuilt" ]; then
  cp "$prebuilt" "$install_root/app/Modelryx.LocalCad.Agent"
else
  if ! command -v dotnet >/dev/null 2>&1; then
    printf '%s\n' "The prebuilt linux-x64 application is missing. Obtain the release package; .NET is required only to build from source." >&2
    exit 1
  fi
  dotnet publish "$project_dir/Modelryx.LocalCad.Agent/Modelryx.LocalCad.Agent.csproj" \
    -c Release -r linux-x64 --self-contained true \
    -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true \
    -o "$install_root/app"
fi

# Install native preprocessors separately and register them in ExternalPreprocessors.
if [ ! -f "$config_root/settings.json" ]; then
  printf '{"ExternalPreprocessors": [], "AllowedOrigins": ["http://localhost:5173"]}\n' > "$config_root/settings.json"
fi
if [ -n "$origins_json" ]; then
  # JSON strings contain no line breaks, so the file can be joined into one line.
  settings=$(tr '\r\n' '  ' < "$config_root/settings.json")
  if printf '%s' "$settings" | grep -q '"AllowedOrigins"'; then
    settings=$(printf '%s' "$settings" |
      sed -E "s|\"AllowedOrigins\"[[:space:]]*:[[:space:]]*(\[[^]]*\]\|null)|\"AllowedOrigins\": [$origins_json]|")
  else
    settings=$(printf '%s' "$settings" |
      sed -E "s|^([^{]*)\{([[:space:]]*\})?|\1{\"AllowedOrigins\": [$origins_json], \2|; s|, ([[:space:]]*\})|\1|")
  fi
  printf '%s\n' "$settings" > "$config_root/settings.json"
fi

desktop_file="$HOME/.local/share/applications/modelryx-local-cad-agent.desktop"
sed "s|__EXECUTABLE__|$install_root/app/Modelryx.LocalCad.Agent|g" \
  "$project_dir/modelryx-local-cad-agent.desktop.in" > "$desktop_file"
chmod +x "$install_root/app/Modelryx.LocalCad.Agent" "$desktop_file"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications"
fi
xdg-mime default modelryx-local-cad-agent.desktop x-scheme-handler/modelryx-cad
printf '%s\n' "Modelryx Local CAD Agent installed: $install_root/app/Modelryx.LocalCad.Agent"
printf '%s\n' "The application is self-contained; the user does not need to install .NET."
if [ "$was_running" = true ]; then
  printf '%s\n' "The running agent was stopped. The web app starts it again when you open a CAD file."
fi
