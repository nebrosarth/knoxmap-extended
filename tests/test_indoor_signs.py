"""Generated fascia assets use the same names as compiled PZ map tiles."""

import tempfile
import unittest
from pathlib import Path
import struct
from xml.sax.saxutils import quoteattr

from knoxbuild.indoor_signs import package_signs, sheet_name, sprites
from tools.extract_tiles import PackReader


class IndoorSignAssets(unittest.TestCase):
    def test_viewpoint_texture_has_correct_horizontal_order_and_uv(self):
        from PIL import Image
        from knoxbuild.viewpoint_signs import _mesh, _texture

        board = Image.new("RGBA", (128, 35), "red")
        board.paste("blue", (64, 0, 128, 35))
        north = _texture(board, "N", 2, 0)
        west = _texture(board, "W", 2, 0)
        self.assertEqual(north.getpixel((20, 20)), (255, 0, 0, 255))
        self.assertEqual(north.getpixel((150, 20)), (0, 0, 255, 255))
        self.assertEqual(west.getpixel((20, 20)), (0, 0, 255, 255))
        self.assertEqual(west.getpixel((150, 20)), (255, 0, 0, 255))
        for direction in ("N", "W"):
            uv = [tuple(map(float, line.split()[1:]))
                  for line in _mesh(direction, 35).splitlines() if line.startswith("vt ")]
            self.assertGreater(uv[0][0], uv[1][0])
            self.assertGreater(uv[2][1], uv[1][1])
            self.assertGreater(uv[24][0], uv[25][0])

    def test_map_package_includes_named_wall_signs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            building = root / "buildings" / "mall.tbx"
            building.parent.mkdir()
            title = "Ригла"
            sheet = sheet_name(title, "pharmacy", "W", 2)
            building.write_text(
                f'<building><furniture layer="WallFurniture" knoxmapSign={quoteattr(title)} '
                'knoxmapKind="pharmacy" knoxmapDirection="W" knoxmapWidth="2">'
                f'<entry orient="W"><tile x="0" y="0" name="{sheet}_000"/></entry></furniture>'
                "</building>",
                encoding="utf-8",
            )
            header = root / "0_0.lotheader"
            header.write_bytes((f"{sheet}_0\n{sheet}_1\n").encode())
            mod = root / "mod"
            info = package_signs(root, mod, [header])
            media = mod / "common" / "media"
            pack = next((media / "texturepacks").glob("*.pack"))
            self.assertIn("pack=" + pack.stem, info)
            model_root = media / "knoxmap-viewpoint-signs"
            manifest = (model_root / "package.properties").read_text(encoding="utf-8")
            for i in range(2):
                sprite = f"{sheet}_{i}"
                self.assertIn(f"bind.{sprite}={sprite},0,0,0,0,1", manifest)
                model = model_root / "models" / sprite
                self.assertIn("mtllib board.mtl", (model / "board.obj").read_text())
                self.assertTrue((model / "board.png").is_file())
            lua = media / "lua/client/KnoxMap_ViewpointSigns.lua"
            self.assertIn("Viewpoint.ModelPacks.register", lua.read_text())
            defs = (media / (pack.stem + ".tiles")).read_bytes()
            self.assertEqual(defs[:12], b"tdef" + struct.pack("<ii", 1, 1))
            self.assertIn((sheet + "\n").encode(), defs)
            self.assertIn(b"attachedW\n", defs)
            reader = PackReader(str(pack))
            try:
                for _, entries, read_png in reader.pages():
                    self.assertEqual([e[0] for e in entries], [sheet + "_0", sheet + "_1"])
                    self.assertTrue(read_png().startswith(b"\x89PNG"))
            finally:
                reader.f.close()
            frames = list(sprites(title, "pharmacy", "W", 2))
            self.assertEqual([im.size for im in frames], [(128, 256)] * 2)
            self.assertTrue(all(im.getbbox() for im in frames))
            obsolete = model_root / "models" / "knoxsign_obsolete_0"
            obsolete.mkdir()
            (obsolete / "board.obj").touch()
            self.assertEqual(package_signs(root, mod, [header]), info)
            self.assertFalse(obsolete.exists())
            # Workshop export carries the complete map mod, including optional models.
            from tools.make_map_workshop import build
            (mod / "mod.info").write_text("name=Sign Test\nid=mod\n" + info, encoding="utf-8")
            workshop = build("mod", root, root / "workshop")
            exported = workshop / "Contents/mods/mod/common/media"
            for asset in (pack, media / (pack.stem + ".tiles"), lua,
                          model_root / "package.properties", model_root / "models" / (sheet + "_0") / "board.obj",
                          model_root / "models" / (sheet + "_0") / "board.mtl",
                          model_root / "models" / (sheet + "_0") / "board.png"):
                self.assertEqual((exported / asset.relative_to(media)).read_bytes(), asset.read_bytes())
            header.write_bytes(b"ordinary_tile_0\n")
            self.assertEqual(package_signs(root, mod, [header]), "")
            self.assertFalse(pack.exists())
            self.assertFalse(lua.exists())
            self.assertFalse(model_root.exists())
