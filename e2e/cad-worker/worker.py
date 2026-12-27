"""Stands in for the Inventor worker in the browser tests.

It follows the worker contract (worker-sdk/contract/openapi.yaml) and writes its results the way
the real worker does. Its "CAD files" are JSON documents written by e2e/support/cad.ts: a part is
a box with a material, an assembly places other files, and a drawing has neither shape nor
material. A result therefore shows which file was processed.
"""

import hashlib
import io
import json
import os
import struct
import zipfile
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response

KEY = os.environ["CAD_WORKER_KEY"]
VERSION = "1.0.0"
DENSITY_KG_M3 = 7850
MEDIA_TYPES = {
    "native-snapshot": "application/json",
    "part-metadata": "application/json",
    "model-preview": "application/json",
    "glb": "model/gltf-binary",
}
CAPABILITIES = {
    "contractVersion": "1.0",
    "cadSystem": "inventor",
    "workerName": "Browser test worker",
    "workerVersion": VERSION,
    "documentKinds": ["part", "assembly", "drawing"],
    "sourceExtensions": [".ipt", ".iam", ".idw", ".dwg"],
    "outputRoles": list(MEDIA_TYPES),
    "dependencyAnalysis": False,
}
# The normal of each face of a unit box, and its corners counterclockwise from outside.
FACES = [
    ((0, 0, 1), [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]),
    ((0, 0, -1), [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)]),
    ((1, 0, 0), [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)]),
    ((-1, 0, 0), [(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)]),
    ((0, 1, 0), [(0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)]),
    ((0, -1, 0), [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]),
]

app = FastAPI()
jobs: dict[str, dict] = {}


class SourceError(Exception):
    pass


def authorized(x_modelryx_worker_key: str = Header(default="")) -> None:
    if x_modelryx_worker_key != KEY:
        raise HTTPException(401, "Invalid worker key")


async def read_form(request: Request) -> dict[str, tuple[str, bytes]]:
    """The media type and content of each part; the server image has no library for forms."""
    boundary = request.headers["content-type"].partition("boundary=")[2].strip('"')
    parts = {}
    for part in (b"\r\n" + await request.body()).split(b"\r\n--" + boundary.encode())[1:-1]:
        head, _, content = part.partition(b"\r\n\r\n")
        headers = head.decode()
        name = headers.partition('name="')[2].partition('"')[0]
        media_type = headers.lower().partition("content-type:")[2].partition("\r\n")[0].strip()
        parts[name] = (media_type, content)
    return parts


def read_document(files: dict[str, bytes], path: str) -> dict:
    if path not in files:
        raise SourceError(f"{path} is not in the package")
    try:
        document = json.loads(files[path])
        if document["kind"] in {"part", "assembly", "drawing"}:
            return document
    except (ValueError, KeyError, TypeError):
        pass
    raise SourceError(f"{path} is not a CAD file of the browser tests")


def occurrences(files, assembly, parent, origin):
    """Every component below an assembly, from the top down, with its place in the model."""
    for component in assembly["components"]:
        document = read_document(files, component["file"])
        occurrence = f"{parent}/{component['name']}" if parent else component["name"]
        place = [a + b for a, b in zip(origin, component["position_mm"], strict=True)]
        yield occurrence, parent, component, document, place
        if document["kind"] == "assembly":
            yield from occurrences(files, document, occurrence, place)


def make_glb(boxes) -> bytes:
    """One mesh per box, in millimeters below a node that scales them to the meters of glTF."""
    binary = bytearray()
    views, accessors, meshes, nodes = [], [], [], []

    def add(values, layout, count, kind, component_type, **limits):
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(values) * 4})
        binary.extend(struct.pack(f"<{len(values)}{layout}", *values))
        accessors.append(
            {
                "bufferView": len(views) - 1,
                "componentType": component_type,
                "count": count,
                "type": kind,
                **limits,
            }
        )
        return len(accessors) - 1

    for metadata, size, place in boxes:
        corners = [
            [p + c * s for p, c, s in zip(place, corner, size, strict=True)]
            for _normal, face in FACES
            for corner in face
        ]
        normals = [value for normal, face in FACES for _corner in face for value in normal]
        triangles = [4 * face + corner for face in range(6) for corner in (0, 1, 2, 0, 2, 3)]
        attributes = {
            "POSITION": add(
                [value for corner in corners for value in corner],
                "f",
                24,
                "VEC3",
                5126,
                min=place,
                max=[p + s for p, s in zip(place, size, strict=True)],
            ),
            "NORMAL": add(normals, "f", 24, "VEC3", 5126),
        }
        indices = add(triangles, "I", 36, "SCALAR", 5125)
        meshes.append(
            {"primitives": [{"attributes": attributes, "indices": indices, "material": 0}]}
        )
        nodes.append(
            {
                "name": metadata.get("occurrenceId", "mesh"),
                "mesh": len(meshes) - 1,
                "extras": {"modelryx": metadata},
            }
        )
    nodes.append({"children": list(range(len(nodes))), "scale": [0.001] * 3})
    color = {"baseColorFactor": [0.2, 0.4, 0.7, 1], "metallicFactor": 0}
    document = json.dumps(
        {
            "asset": {"version": "2.0", "generator": "modelryx-e2e"},
            "scene": 0,
            "scenes": [{"nodes": [len(nodes) - 1]}],
            "nodes": nodes,
            "meshes": meshes,
            "materials": [{"pbrMetallicRoughness": color, "doubleSided": True}],
            "accessors": accessors,
            "bufferViews": views,
            "buffers": [{"byteLength": len(binary)}],
        }
    ).encode()
    document += b" " * (-len(document) % 4)
    return b"".join(
        [
            struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(document) + 8 + len(binary)),
            struct.pack("<I4s", len(document), b"JSON"),
            document,
            struct.pack("<I4s", len(binary), b"BIN\0"),
            bytes(binary),
        ]
    )


def preview_item(occurrence, parent, part, name, node_type, cad_type, **extra) -> dict:
    return {
        "schemaVersion": 1,
        "nodeType": node_type,
        "cadType": cad_type,
        "partId": part,
        "occurrenceId": occurrence,
        "parentOccurrenceId": parent,
        "name": name,
        "display": {"visible": True},
        **extra,
    }


def convert(files: dict[str, bytes], root: str) -> dict[str, bytes]:
    document = read_document(files, root)
    kind = document["kind"]
    filename = root.rsplit("/", 1)[-1]
    top = "inventor-root"
    items = [
        preview_item(top, None, top, filename, "assembly" if kind == "assembly" else "part", kind)
    ]
    boxes = []
    count = subassemblies = 0
    if kind == "part":
        # The real worker writes a single part without an occurrence ID.
        boxes.append(({"partId": "step-model"}, document["size_mm"], [0.0] * 3))
    if kind == "assembly":
        for occurrence, parent, component, child, place in occurrences(
            files, document, "", [0.0] * 3
        ):
            count += 1
            node_type = child["kind"]
            subassemblies += node_type == "assembly"
            items.append(
                preview_item(
                    occurrence,
                    parent or top,
                    component["file"],
                    component["name"],
                    node_type,
                    "ComponentOccurrence",
                    renderOccurrenceIds=[occurrence],
                    properties={"document_path": component["file"], "quantity": 1},
                )
            )
            if node_type == "part":
                node = {
                    "partId": component["file"],
                    "occurrenceId": occurrence,
                    "nodeType": "part",
                }
                boxes.append((node, child["size_mm"], place))

    volume = sum(x * y * z for _node, (x, y, z), _place in boxes)
    area = sum(2 * (x * y + y * z + x * z) for _node, (x, y, z), _place in boxes)
    extent = [
        max((place[axis] + size[axis] for _node, size, place in boxes), default=0)
        - min((place[axis] for _node, _size, place in boxes), default=0)
        for axis in range(3)
    ]
    physical = {}
    if boxes:
        physical = {"mass_kg": volume * DENSITY_KG_M3 / 1e9, "density_kg_m3": DENSITY_KG_M3}
    if kind == "part" and document["material"]:
        material = document["material"]
        physical["material"] = {"name": material, "normalized_name": material}
    measured = "complete" if boxes else "not_applicable"
    metadata = {
        "schema": "modelryx.part-metadata",
        "schema_version": "1.0",
        "source": {
            "system": "inventor",
            "system_version": "browser-tests",
            "worker": "modelryx-e2e-worker",
            "worker_version": VERSION,
            "extracted_at": datetime.now(UTC).isoformat(),
        },
        "identity": {
            "name": filename,
            "kind": "unknown" if kind == "drawing" else kind,
            "part_number": document["name"],
            "revision": "A",
        },
        "geometry": {
            "bounding_box": dict(zip(("x_mm", "y_mm", "z_mm"), extent, strict=True)),
            "shape": {"volume_mm3": volume, "surface_area_mm2": area},
        },
        "physical": physical,
        "assembly": {
            "is_assembly": kind == "assembly",
            "instance_count": count,
            "unique_component_count": count,
            "subassembly_count": subassemblies,
        },
        "properties": {"document_type": kind},
        "quality": {
            "geometry": measured,
            "physical": measured,
            "features": "not_applicable",
            "assembly": "complete" if kind == "assembly" else "not_applicable",
            "warnings": [],
        },
    }
    outputs = {
        "native-snapshot": json.dumps(document).encode(),
        "part-metadata": json.dumps(metadata).encode(),
        "model-preview": json.dumps(
            {"schemaVersion": 1, "rootOccurrenceId": top, "items": items}
        ).encode(),
    }
    if boxes:
        outputs["glb"] = make_glb(boxes)
    return outputs


@app.get("/health")
@app.get("/ready")
def ready() -> dict:
    return {"status": "ready"}


@app.get("/api/v1/capabilities", dependencies=[Depends(authorized)])
def capabilities() -> dict:
    return CAPABILITIES


@app.post("/api/v1/jobs", status_code=202, dependencies=[Depends(authorized)])
async def create_job(http_request: Request, response: Response) -> dict:
    form = await read_form(http_request)
    request = json.loads(form["request"][1])
    media_type, source = form["source"]
    root = request["source"]["rootPath"]
    job_id = request["jobId"]
    if hashlib.sha256(source).hexdigest() != request["source"]["sha256"]:
        raise HTTPException(400, "The source does not match its hash")
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    record = {"id": job_id, "progress": 100}
    outputs = {}
    try:
        files = {root: source}
        if media_type == "application/zip":
            with zipfile.ZipFile(io.BytesIO(source)) as archive:
                files = {name: archive.read(name) for name in archive.namelist()}
        outputs = convert(files, root)
    except SourceError as error:
        reason = {"code": "INVALID_SOURCE", "message": str(error), "retryable": False}
        record |= {"state": "Failed", "stage": "Extracting"}
        record["error"] = {**reason, "stage": "Extracting"}
    else:
        wanted = {*request["requiredOutputs"], *request["preferredOutputs"]}
        manifests = [
            {
                "role": role,
                "mediaType": MEDIA_TYPES[role],
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "downloadUrl": f"/api/v1/jobs/{job_id}/outputs/{role}",
                "provenance": {"source_role": "native-snapshot", "generator": "modelryx-e2e"},
            }
            for role, data in outputs.items()
            if role in wanted
        ]
        copied = ("contractVersion", "jobId", "attempt", "cadSystem", "configuration")
        record |= {"state": "ReadyToPublish", "stage": "Completed"}
        record["result"] = {
            **{key: request[key] for key in copied},
            "sourceSha256": request["source"]["sha256"],
            "adapterVersion": VERSION,
            "status": "complete",
            "warnings": [],
            "outputs": manifests,
        }
    jobs[job_id] = {"record": record, "outputs": outputs}
    return record


@app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(authorized)])
def job(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "Unknown job")
    return jobs[job_id]["record"]


@app.post("/api/v1/jobs/{job_id}/cancel", status_code=202, dependencies=[Depends(authorized)])
def cancel(job_id: str) -> dict:
    return job(job_id)


@app.get("/api/v1/jobs/{job_id}/outputs/{role}", dependencies=[Depends(authorized)])
def output(job_id: str, role: str) -> Response:
    data = jobs.get(job_id, {}).get("outputs", {}).get(role)
    if data is None:
        raise HTTPException(404, "Unknown output")
    return Response(data, media_type=MEDIA_TYPES[role])
