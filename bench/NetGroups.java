// Read a frozen DSN with the same Freerouting library as its clearance review.
// The JSON DRC lists two sets together. Print their individual membership.
import app.freerouting.board.model.items.Connectable;
import app.freerouting.board.model.items.Item;
import app.freerouting.board.model.items.Pin;
import app.freerouting.io.BoardReadResult;
import app.freerouting.io.specctra.DsnReader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.TreeMap;

class NetGroups {
  public static void main(String[] args) throws Exception {
    if (args.length != 2) throw new IllegalArgumentException("Pass a frozen DSN and a net name");
    var path = Path.of(args[0]);
    var result = DsnReader.readBoard(Files.readAllBytes(path), null, null, path.getFileName().toString());
    if (!(result instanceof BoardReadResult.Success s)) throw new IllegalArgumentException(result.toString());
    var board = s.board();
    board.rules.setExactCopper(true);
    var items = new ArrayList<Item>();
    for (var item : board.getItems()) {
      if (item instanceof Connectable && item.netCount() > 0 &&
          args[1].equals(board.rules.nets.get(item.getNetNumber(0)).name)) items.add(item);
    }
    if (items.isEmpty()) throw new IllegalArgumentException("Net not found");
    var seen = new HashSet<Item>();
    int groups = 0;
    for (var item : items) {
      if (seen.contains(item)) continue;
      var group = new HashSet<Item>(item.getConnectedSet(item.getNetNumber(0)));
      group.retainAll(items);
      if (group.isEmpty()) throw new IllegalStateException("Empty connected set");
      var kinds = new TreeMap<String,Integer>();
      var pins = new ArrayList<String>();
      var ids = new ArrayList<Integer>();
      for (var member : group) {
        kinds.merge(member.getClass().getSimpleName(), 1, Integer::sum);
        if (member instanceof Pin pin) pins.add(pin.componentName()+"."+pin.name());
        ids.add(member.getId());
      }
      seen.addAll(group);
      pins.sort(null);
      ids.sort(null);
      System.out.println("Group " + (++groups) + " " + kinds + " pins=" + pins +
          (ids.size() <= 32 ? " ids=" + ids : ""));
    }
    System.out.printf("%s  %d items  %d groups%n", args[1], seen.size(), groups);
  }
}
