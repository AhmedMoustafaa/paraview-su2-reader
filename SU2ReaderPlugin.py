"""
ParaView Plugin: SU2 Mesh Reader
Supports SU2 format v7/v8 (and older formats with trailing node IDs).

Based on the meshio SU2 reader implementation.

Install:
    Tools → Manage Plugins → Load New → SU2ReaderPlugin.py
    Check "Auto Load" to persist across sessions.

After loading, .su2 files appear in File → Open automatically.

Cell data array "BoundaryTag" lets you color/select boundaries:
    0          = interior volume cells
    1,2,3,...  = boundary markers (in order of appearance)

Field data arrays "TagIDs" and "TagNames" map integer IDs to the
original MARKER_TAG strings (e.g. 1 → "inlet", 2 → "wall", ...).
"""

from paraview.util.vtkAlgorithm import (
    VTKPythonAlgorithmBase,
    smproxy,
    smproperty,
    smdomain,
)
from vtkmodules.vtkCommonDataModel import vtkUnstructuredGrid
from vtkmodules.vtkCommonCore import vtkPoints, vtkIdList, vtkIntArray, vtkStringArray

# SU2 follows VTK element type numbering directly — no remapping needed.
SU2_TYPE_TO_NUMNODES = {
    3:  2,  # line          → VTK_LINE
    5:  3,  # triangle      → VTK_TRIANGLE
    9:  4,  # quad          → VTK_QUAD
    10: 4,  # tetra         → VTK_TETRA
    12: 8,  # hexahedron    → VTK_HEXAHEDRON
    13: 6,  # wedge         → VTK_WEDGE
    14: 5,  # pyramid       → VTK_PYRAMID
}


@smproxy.reader(
    name="SU2MeshReader",
    label="SU2 Mesh Reader",
    extensions="su2",
    file_description="SU2 Mesh Files (.su2)",
)
class SU2MeshReader(VTKPythonAlgorithmBase):
    def __init__(self):
        super().__init__(
            nInputPorts=0, nOutputPorts=1, outputType="vtkUnstructuredGrid"
        )
        self._filename = None

    @smproperty.stringvector(name="FileName")
    @smdomain.filelist()
    def SetFileName(self, fname):
        if self._filename != fname:
            self._filename = fname
            self.Modified()

    def RequestData(self, request, inInfo, outInfo):
        output = vtkUnstructuredGrid.GetData(outInfo)

        dim = 0
        points_coords = []   # list of [x, y] or [x, y, z]
        all_cells = []       # list of (vtk_type: int, nodes: list[int])
        cell_tags = []       # parallel int tag per cell (0 = interior)

        next_tag_id = 0
        tag_name_map = {0: "interior"}   # int id → original MARKER_TAG string

        with open(self._filename, "r") as f:
            while True:
                line = f.readline()
                if not line:
                    break  # EOF

                line = line.strip()
                if not line or line.startswith("%"):
                    continue
                if "=" not in line:
                    continue

                name, rest = line.split("=", 1)
                name = name.strip()
                rest = rest.strip()

                # ----------------------------------------------------------------
                # NDIME
                # ----------------------------------------------------------------
                if name == "NDIME":
                    dim = int(rest)

                # ----------------------------------------------------------------
                # NPOIN
                # Handles:
                #   "NPOIN= 51847"          (new format)
                #   "NPOIN= 51847\t51847"   (old format: nPoints nPointsDomain)
                # Point lines may have trailing local/global IDs:
                #   "x y"           → 2D, no extra
                #   "x y id"        → 2D, 1 extra
                #   "x y z id id"   → 3D, 2 extra  ← this mesh
                # ----------------------------------------------------------------
                elif name == "NPOIN":
                    num_verts = int(rest.split()[0])

                    # Peek at first point line to count extra columns
                    first_vals = f.readline().split()
                    extra_cols = len(first_vals) - dim   # usually 0, 1, or 2
                    points_coords.append(
                        [float(v) for v in first_vals[:dim]]
                    )

                    for _ in range(num_verts - 1):
                        vals = f.readline().split()
                        points_coords.append(
                            [float(v) for v in vals[:dim]]
                        )

                # ----------------------------------------------------------------
                # NELEM  (volume / interior cells)
                # Element line format:
                #   su2_type  n0 n1 ... nk          (no trailing ID)
                #   su2_type  n0 n1 ... nk  elem_id (trailing element ID)
                # Detect which format by checking len vs nnodes+1 or nnodes+2.
                # ----------------------------------------------------------------
                elif name == "NELEM":
                    num_elems = int(rest)
                    first_str = f.readline()
                    first_vals = first_str.split()
                    su2_type = int(first_vals[0])
                    nnodes = SU2_TYPE_TO_NUMNODES[su2_type]
                    # slice [1 : nnodes+1] always gives the node list regardless
                    # of whether a trailing element ID is present or not.
                    nodes = [int(v) for v in first_vals[1 : nnodes + 1]]
                    all_cells.append((su2_type, nodes))
                    cell_tags.append(0)  # interior

                    for _ in range(num_elems - 1):
                        vals = f.readline().split()
                        su2_type = int(vals[0])
                        nnodes = SU2_TYPE_TO_NUMNODES[su2_type]
                        nodes = [int(v) for v in vals[1 : nnodes + 1]]
                        all_cells.append((su2_type, nodes))
                        cell_tags.append(0)

                # ----------------------------------------------------------------
                # MARKER_TAG  — try to parse as int, else increment counter
                # ----------------------------------------------------------------
                elif name == "MARKER_TAG":
                    tag_str = rest.strip()
                    try:
                        next_tag_id = int(tag_str)
                    except ValueError:
                        next_tag_id += 1
                    tag_name_map[next_tag_id] = tag_str

                # ----------------------------------------------------------------
                # MARKER_ELEMS  (boundary cells — same logic as NELEM)
                # ----------------------------------------------------------------
                elif name == "MARKER_ELEMS":
                    num_elems = int(rest)
                    first_str = f.readline()
                    first_vals = first_str.split()
                    su2_type = int(first_vals[0])
                    nnodes = SU2_TYPE_TO_NUMNODES[su2_type]
                    nodes = [int(v) for v in first_vals[1 : nnodes + 1]]
                    all_cells.append((su2_type, nodes))
                    cell_tags.append(next_tag_id)

                    for _ in range(num_elems - 1):
                        vals = f.readline().split()
                        su2_type = int(vals[0])
                        nnodes = SU2_TYPE_TO_NUMNODES[su2_type]
                        nodes = [int(v) for v in vals[1 : nnodes + 1]]
                        all_cells.append((su2_type, nodes))
                        cell_tags.append(next_tag_id)

                # Skip FFD_*, NMARK, and any other unrecognised keywords silently.

        # --------------------------------------------------------------------
        # Build vtkPoints  (2D meshes get z=0 appended)
        # --------------------------------------------------------------------
        vtk_points = vtkPoints()
        if dim == 2:
            for x, y in points_coords:
                vtk_points.InsertNextPoint(x, y, 0.0)
        else:
            for x, y, z in points_coords:
                vtk_points.InsertNextPoint(x, y, z)
        output.SetPoints(vtk_points)

        # --------------------------------------------------------------------
        # Insert cells
        # IMPORTANT: Allocate() must be called before InsertNextCell,
        # otherwise VTK's internal cell array is null → SIGSEGV.
        # --------------------------------------------------------------------
        output.Allocate(len(all_cells))
        for vtk_type, nodes in all_cells:
            id_list = vtkIdList()
            for n in nodes:
                id_list.InsertNextId(n)
            output.InsertNextCell(vtk_type, id_list)

        # --------------------------------------------------------------------
        # Cell data: BoundaryTag
        #   0          = interior volume cells
        #   1, 2, ...  = boundary markers in order of appearance
        # Use "Color By → BoundaryTag" in ParaView to isolate boundaries.
        # --------------------------------------------------------------------
        tag_array = vtkIntArray()
        tag_array.SetName("BoundaryTag")
        for tag in cell_tags:
            tag_array.InsertNextValue(tag)
        output.GetCellData().AddArray(tag_array)

        # --------------------------------------------------------------------
        # Field data: TagIDs + TagNames legend
        # Inspect via Filters → Data Summary or in the SpreadSheet View.
        # --------------------------------------------------------------------
        tag_ids_arr = vtkIntArray()
        tag_ids_arr.SetName("TagIDs")
        tag_names_arr = vtkStringArray()
        tag_names_arr.SetName("TagNames")
        for tid, tname in sorted(tag_name_map.items()):
            tag_ids_arr.InsertNextValue(tid)
            tag_names_arr.InsertNextValue(tname)
        output.GetFieldData().AddArray(tag_ids_arr)
        output.GetFieldData().AddArray(tag_names_arr)

        return 1
