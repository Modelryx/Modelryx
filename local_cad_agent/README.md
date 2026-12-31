# Local CAD Agent

The agent opens a native file dialog, runs dependency analysis on the user's computer,
and returns an isolated CAD package to the browser. It listens on `127.0.0.1:47832`.
Native preprocessors are installed separately. **Open CAD File** for `.FCStd`
also requires a local FreeCAD runtime and a built/published FreeCAD preprocessor
executable registered with this agent. Installing the agent alone does not
register that executable. Follow the [client setup steps](../DEVELOPMENT.md#enable-open-cad-file-for-freecad)
on each user's machine, including matching the server worker ID and restarting
the agent after registration. Other CAD systems use independently installed preprocessors
registered against an external worker ID; this repository contains no vendor SDK integration.

The Open CAD File dialog groups formats by the platform's CAD system ID and displays the catalog
name. It retains the worker registration ID and advertised system when matching the installed
preprocessor.

## Installation

Run the commands below from the repository root on the computer that holds the CAD
files and runs the browser. Deploy the remote conversion worker separately.

On Windows, run `./local_cad_agent/install-windows.ps1`. A release package uses its prebuilt,
self-contained executable. Source installations require the .NET 10 SDK; `-BuildFromSource`
forces rebuilding the agent. Set `-AllowedOrigins` to your frontend's origins. A running agent is
stopped, replaced and started again.

On Linux, use `./local_cad_agent/install-linux.sh`, with
`--allowed-origins 'https://pdm.example.com'` for your frontend's origins. Install FreeCAD and a supported native
file dialog utility as described by that script. Windows-only external runtimes must be
installed and supported by their own preprocessor distributions.

The installer preserves `ExternalPreprocessors` and `AllowedOrigins` in `app/settings.json`
on reinstall. Additional preprocessors are not built or discovered automatically.

## External preprocessors

Configure the remote worker under **Administration > Operations**, or configure the
external FreeCAD server URL in Operations. The worker advertises its name, version, CAD system,
source extensions, document kinds, and output roles through its capabilities endpoint. The local
file dialog uses those declarations, including when multiple systems share an extension.

Use the installed `app/register-preprocessor.ps1` with `WorkerId`, `CadSystem`, `Version`,
`Extensions`, `SourceDirectory`, and `Executable`. Copy the complete executable distribution.
The worker ID, CAD system, and extension must match the server registration.

The executable receives two arguments: `<absolute-source-path> <output-directory>`.
It owns native runtime discovery, environment setup, reference resolution, package isolation,
and cleanup of native processes. It returns the neutral dependency-report contract documented
in the [worker SDK](../worker-sdk/README.md).

The agent validates the package and refuses unsupported formats or ambiguous registrations.
A process cancelled by the agent is terminated with its child process tree. External runtime
processes started independently of that tree remain the preprocessor's responsibility.

## Configuration

`settings.json` is loaded from the application directory or the per-user configuration directory.
Supported settings are `ExternalPreprocessors` and `AllowedOrigins`. Native runtime settings
belong to the separately installed preprocessor. FreeCAD uses `MODELRYX_FREECAD_CMD`.
The generic agent installs no FreeCAD scripts, extraction code or converter dependencies.
`MODELRYX_ALLOWED_ORIGINS` overrides configured web origins.

## Security and verification

Only configured web origins and origin-free local clients can use the loopback API. File
selection requires the native dialog; packages must stay inside the agent workspace and
pass isolation and path validation. Packages are removed after download, or one hour after the
page last asked for them.

Creo writes every save as a new file, such as `bracket.prt.3`. The file dialog shows these files and
the package holds the model as `bracket.prt`.

```powershell
dotnet run --project local_cad_agent/tests/Modelryx.LocalCad.Agent.Tests
./local_cad_agent/tests/Test-WindowsInstaller.ps1
```

These checks exercise generic system routing, shared extensions, ambiguous registrations,
external executable dispatch, source installation, bundled releases, and reinstall settings.
