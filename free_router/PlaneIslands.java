// Extract disjoint fills from the exact Freerouting board used by the physical review.
import app.freerouting.io.BoardReadResult;
import app.freerouting.io.specctra.DsnReader;
import app.freerouting.board.model.structure.Unit;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Locale;
import org.locationtech.jts.geom.Coordinate;
import org.locationtech.jts.geom.GeometryFactory;
import org.locationtech.jts.simplify.TopologyPreservingSimplifier;

class PlaneIslands {
  public static void main(String[] args) throws Exception {
    if (args.length != 3) throw new IllegalArgumentException("Expected frozen DSN, net, layer number");
    var file = Path.of(args[0]);
    var read = DsnReader.readBoard(Files.readAllBytes(file), null, null, file.getFileName().toString());
    if (!(read instanceof BoardReadResult.Success ok)) throw new IllegalArgumentException(read.toString());
    var board = ok.board();
    board.rules.setExactCopper(true);
    var convert = board.communication.coordinateTransform;
    double mm = board.communication.getResolution(Unit.MM);
    double mil = mm * 0.0254;
    var factory = new GeometryFactory();
    int planes = 0;
    for (var ca : board.getConductionAreas()) {
      if (ca.getLayer()!=Integer.parseInt(args[2]) || ca.netCount()!=1 ||
          !args[1].equals(board.rules.nets.get(ca.getNetNumber(0)).name)) continue;
      planes++;
      var islands = new ArrayList<>(ca.getDetailedFillArea().decomposeIntoIslands());
      islands.sort((a,b)->Double.compare(b.getArea(),a.getArea()));
      for (int i=0; i<islands.size(); i++) {
        var island=islands.get(i);
        System.out.printf(Locale.ROOT,"FILL %d %.8f", i, island.getArea()/(mm*mm));
        if (i>0 && island.getArea()>mil*mil*.1) {
          var ring = new ArrayList<Coordinate>();
          for (var point : island.toContours().get(0).outer()) ring.add(new Coordinate(point.x,point.y));
          if (!ring.get(0).equals2D(ring.get(ring.size()-1))) ring.add(ring.get(0));
          var shape = factory.createPolygon(ring.toArray(Coordinate[]::new));
          var expanded = shape.buffer(.25*mil,2);
          var outline = TopologyPreservingSimplifier.simplify(expanded,.05*mil);
          var boundary = ((org.locationtech.jts.geom.Polygon)outline).getExteriorRing();
          for (var p : boundary.getCoordinates())
            System.out.printf(Locale.ROOT," %.5f %.5f",convert.boardToDsn(p.x),convert.boardToDsn(p.y));
        }
        System.out.println();
      }
    }
    if (planes!=1) throw new IllegalStateException("Expected one fill");
  }
}
