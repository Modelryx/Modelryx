// Download catalog for CAD worker packages.
//
// To publish a package, attach the ZIP to a GitHub release and fill in `version`, `url`,
// `sha256` and `releaseNotes` below. A package with an empty `url` is shown as "coming soon".
// This file is plain JavaScript (not JSON) so the site also works when opened from disk.
window.MODELRYX_DOWNLOADS = {
  workers: [
    {
      id: "autocad",
      name: "AutoCAD worker",
      cadSystem: "autocad",
      summary: "Windows HTTP worker that extracts metadata from AutoCAD drawings and produces previews and derived outputs for Modelryx.",
      formats: [".dwg", ".dxf"],
      port: 5080,
      platform: "Windows (x64)",
      requires: "Licensed AutoCAD or AutoCAD Mechanical on the worker host",
      version: "",
      releaseNotes: "",
      packages: [
        { label: "Server worker (.zip)", url: "", sha256: "" },
        { label: "Local preprocessor (.zip)", url: "", sha256: "" }
      ]
    },
    {
      id: "inventor",
      name: "Inventor worker",
      cadSystem: "inventor",
      summary: "Windows HTTP worker that extracts parts, assemblies, model states and drawings from Autodesk Inventor and produces previews and derived outputs for Modelryx.",
      formats: [".ipt", ".iam"],
      port: 5091,
      platform: "Windows (x64)",
      requires: "Licensed Autodesk Inventor (Professional) on the worker host",
      version: "",
      releaseNotes: "",
      packages: [
        { label: "Server worker (.zip)", url: "", sha256: "" },
        { label: "Local preprocessor (.zip)", url: "", sha256: "" }
      ]
    }
  ]
};
