/**
  Plunge path coordinate dump.
  One CSV row per rapid, linear, or circular move.
  Coordinates are in the post output unit (millimeters when posted that way).
*/

description = "Plunge path coordinate dump";
vendor = "Manufacturing Foundations";
certificationLevel = 2;
extension = "csv";
capabilities = CAPABILITY_MILLING;
allowHelicalMoves = true;
allowSpiralMoves = true;
allowedCircularPlanes = undefined;
maximumCircularSweep = toRad(540);
minimumCircularRadius = spatial(0.01, MM);
maximumCircularRadius = spatial(100000, MM);

var px = 0;
var py = 0;
var pz = 0;
var hasPosition = false;
var numberFormat = createFormat({decimals: 4, forceDecimal: true});

function num(value) {
  return numberFormat.format(value);
}

function movementName() {
  if (typeof movement == "undefined") {
    return "unknown";
  }
  switch (movement) {
  case MOVEMENT_RAPID:
    return "rapid";
  case MOVEMENT_LEAD_IN:
    return "lead_in";
  case MOVEMENT_CUTTING:
    return "cutting";
  case MOVEMENT_LEAD_OUT:
    return "lead_out";
  case MOVEMENT_LINK_TRANSITION:
    return "link_transition";
  case MOVEMENT_LINK_DIRECT:
    return "link_direct";
  case MOVEMENT_RAMP_HELIX:
    return "ramp_helix";
  case MOVEMENT_RAMP_PROFILE:
    return "ramp_profile";
  case MOVEMENT_RAMP_ZIG_ZAG:
    return "ramp_zigzag";
  case MOVEMENT_RAMP:
    return "ramp";
  case MOVEMENT_PLUNGE:
    return "plunge";
  case MOVEMENT_PREDRILL:
    return "predrill";
  case MOVEMENT_FINISH_CUTTING:
    return "finish_cutting";
  case MOVEMENT_HIGH_FEED:
    return "high_feed";
  case MOVEMENT_REDUCED:
    return "reduced";
  case MOVEMENT_EXTENDED:
    return "extended";
  default:
    return "movement_" + movement;
  }
}

function remember(x, y, z) {
  px = x;
  py = y;
  pz = z;
  hasPosition = true;
}

function onOpen() {
  writeln("type,movement,x0,y0,z0,x1,y1,z1,cx,cy,cz,dir,radius");
}

function onSection() {
  var position = getCurrentPosition();
  remember(position.x, position.y, position.z);
  writeln("# section " + currentSection.getId());
}

function writeLinear(kind, x, y, z) {
  if (!hasPosition) {
    remember(x, y, z);
  }
  writeln([
    kind,
    movementName(),
    num(px), num(py), num(pz),
    num(x), num(y), num(z),
    "", "", "", "", ""
  ].join(","));
  remember(x, y, z);
}

function onRapid(x, y, z) {
  writeLinear("rapid", x, y, z);
}

function onLinear(x, y, z, feed) {
  writeLinear("linear", x, y, z);
}

function onRapid5D(x, y, z, a, b, c) {
  writeLinear("rapid", x, y, z);
}

function onLinear5D(x, y, z, a, b, c, feed) {
  writeLinear("linear", x, y, z);
}

function wrapPi(value) {
  while (value > Math.PI) {
    value -= Math.PI * 2.0;
  }
  while (value < -Math.PI) {
    value += Math.PI * 2.0;
  }
  return value;
}

function onSpiral(clockwise, cx, cy, cz, x, y, z, r0, r1, turns) {
  if (!hasPosition) {
    remember(x, y, z);
    return;
  }
  var sweep = Math.abs(turns) * Math.PI * 2.0;
  if (sweep < 1.0e-9) {
    writeLinear("linear", x, y, z);
    return;
  }
  var angle0 = Math.atan2(py - cy, px - cx);
  var angle1 = Math.atan2(y - cy, x - cx);
  var signed = (clockwise ? -1.0 : 1.0) * sweep;
  if (Math.abs(wrapPi(angle0 + signed - angle1)) > Math.abs(wrapPi(angle0 - signed - angle1))) {
    signed = -signed;
  }
  var z0 = pz;
  var steps = Math.max(1, Math.ceil(sweep / (Math.PI / 90.0)));
  for (var i = 1; i <= steps; ++i) {
    if (i == steps) {
      writeLinear("linear", x, y, z);
      break;
    }
    var fraction = i / steps;
    var angle = angle0 + signed * fraction;
    var radius = r0 + (r1 - r0) * fraction;
    writeLinear(
      "linear",
      cx + radius * Math.cos(angle),
      cy + radius * Math.sin(angle),
      z0 + (z - z0) * fraction
    );
  }
}

function onCircular(clockwise, cx, cy, cz, x, y, z, feed) {
  if (!hasPosition) {
    remember(x, y, z);
  }
  var radius = Math.sqrt((x - cx) * (x - cx) + (y - cy) * (y - cy));
  writeln([
    "arc",
    movementName(),
    num(px), num(py), num(pz),
    num(x), num(y), num(z),
    num(cx), num(cy), num(cz),
    clockwise ? "CW" : "CCW",
    num(radius)
  ].join(","));
  remember(x, y, z);
}

function onCyclePoint(x, y, z) {
  var top = z;
  if (typeof cycle != "undefined" && cycle.retract != undefined) {
    top = cycle.retract;
  }
  writeln([
    "cycle",
    "drill",
    num(x), num(y), num(top),
    num(x), num(y), num(z),
    "", "", "", "", ""
  ].join(","));
  remember(x, y, z);
}

function onClose() {
}
