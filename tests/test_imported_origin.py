"""Real failure regressions: a non-centred EasyEDA project must align DSN pads and SES copper."""
import json
from pathlib import Path
import tempfile
import unittest

from free_router.io_easyeda import load_board
from free_router.copper import CopperGraph, connectivity_report

DSN = '''(PCB shifted
 (resolution mil 1000)
 (structure (boundary (rect pcb 0 0 1000 600))
   (layer TopLayer (type signal)) (layer BottomLayer (type signal))
   (rule (width 5) (clearance 6)))
 (placement (component image (place u1 0 0 front 0)))
 (library (image image (pin p a 100 100) (pin p b 900 500))
   (padstack p (shape (rect TopLayer -5 -10 5 10))))
 (network (net S (pins u1-a u1-b))))'''
SES = '''(session s (routes (resolution mil 1000)
 (network_out (net S (wire (path TopLayer 5000 100000 100000 900000 500000))))))'''

class ImportedOrigin(unittest.TestCase):
    def load(self, dx, dy, explicit=False, half_only=False):
        raw={'comps':[]}
        for i,(x,y) in enumerate(((100,100),(900,500)),1):
            x,y=x+dx,y+dy
            raw['comps'].append({'des':f'J{i}','fp':'PAD','layer':1,'rot':0,'x':x,'y':y,
              'bbox':{'minX':x-8,'minY':y-12,'maxX':x+8,'maxY':y+12},
              'pins':[{'n':'1','net':'S','x':x,'y':y}]})
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)
            (p/'board.json').write_text(json.dumps(raw),encoding='utf-8')
            (p/'route.dsn').write_text(DSN,encoding='utf-8')
            (p/'route.ses').write_text(SES,encoding='utf-8')
            spec=None
            if explicit or half_only:
                spec=str(p/'floorplan.json')
                values={'board_half_x':500,'board_half_y':300}
                if explicit:
                    values.update({'board_center_x':dx+500,'board_center_y':dy+300,
                                   'dsn_offset_x':-dx,'dsn_offset_y':-dy})
                (p/'floorplan.json').write_text(json.dumps(values),encoding='utf-8')
            return load_board(str(p/'board.json'),str(p/'route.ses'),spec,str(p/'route.dsn'))

    def test_imported_origin_aligns_actual_pad_geometry_and_copper(self):
        b=self.load(325,-2440)
        self.assertEqual(b.outline,(325,-2440,1325,-1840))
        self.assertEqual(b.source['dsn_to_board_offset'],[325,-2440])
        self.assertEqual((b.pad('J1.1').w,b.pad('J1.1').h),(10,20))
        self.assertEqual(connectivity_report(b,CopperGraph(b))['unrouted'],[])
        self.assertAlmostEqual(b.segs[0].x1,b.pad('J1.1').x)
        self.assertAlmostEqual(b.segs[0].y2,b.pad('J2.1').y)

    def test_dimensions_without_center_use_the_matched_editor_frame(self):
        board = self.load(325, -2440, half_only=True)
        self.assertEqual(board.outline, (325, -2440, 1325, -1840))
        self.assertEqual(connectivity_report(board, CopperGraph(board))['unrouted'], [])

    def test_explicit_offset_and_centred_legacy_are_translation_invariant(self):
        moved=self.load(325,-2440,explicit=True)
        old=self.load(-500,-300)
        self.assertEqual(old.outline,(-500,-300,500,300))
        self.assertAlmostEqual(old.segs[0].length,moved.segs[0].length)
        self.assertEqual(connectivity_report(moved,CopperGraph(moved))['unrouted'],[])
