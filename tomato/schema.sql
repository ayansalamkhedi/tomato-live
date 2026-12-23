CREATE TABLE IF NOT EXISTS actors (
  id TEXT PRIMARY KEY,
  role TEXT NOT NULL CHECK(role IN ('customer','restaurant','rider','admin')),
  lat REAL NOT NULL, lng REAL NOT NULL,
  capacity INTEGER NOT NULL CHECK(capacity BETWEEN 0 AND 20)
);
-- One mutable location per rider. The integer key maps to SQLite's spatial index.
CREATE TABLE IF NOT EXISTS positions (
  k INTEGER PRIMARY KEY, rider_id TEXT UNIQUE NOT NULL REFERENCES actors(id),
  lat REAL NOT NULL, lng REAL NOT NULL, seen REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS geo USING rtree(k, min_lat, max_lat, min_lng, max_lng);
CREATE TRIGGER IF NOT EXISTS position_insert AFTER INSERT ON positions BEGIN
  INSERT INTO geo VALUES (new.k,new.lat,new.lat,new.lng,new.lng);
END;
CREATE TRIGGER IF NOT EXISTS position_update AFTER UPDATE OF lat,lng ON positions
WHEN old.lat != new.lat OR old.lng != new.lng BEGIN
  UPDATE geo SET min_lat=new.lat,max_lat=new.lat,min_lng=new.lng,max_lng=new.lng WHERE k=new.k;
END;
CREATE TRIGGER IF NOT EXISTS position_delete AFTER DELETE ON positions BEGIN
  DELETE FROM geo WHERE k=old.k;
END;
CREATE INDEX IF NOT EXISTS recent ON positions(seen);

CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL REFERENCES actors(id),
  restaurant_id TEXT NOT NULL REFERENCES actors(id),
  rider_id TEXT REFERENCES actors(id),
  status TEXT NOT NULL CHECK(status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
  total_minor INTEGER NOT NULL CHECK(total_minor>0),
  paid INTEGER NOT NULL DEFAULT 0 CHECK(paid IN (0,1)),
  items TEXT NOT NULL,
  pickup_lat REAL NOT NULL, pickup_lng REAL NOT NULL,
  drop_lat REAL NOT NULL, drop_lng REAL NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL, assigned_at REAL,
  idem_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
  UNIQUE(customer_id,idem_key),
  CHECK(paid OR status IN ('PLACED','CANCELLED')),
  CHECK(status NOT IN ('PICKED_UP','DELIVERED') OR rider_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS rider_load ON orders(rider_id,status);
CREATE INDEX IF NOT EXISTS by_status ON orders(status,updated);
CREATE TABLE IF NOT EXISTS payments (
  event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
  amount_minor INTEGER NOT NULL, received REAL NOT NULL
);
-- READY and the work item commit together. While offered, due is the expiry time.
CREATE TABLE IF NOT EXISTS jobs (
  order_id TEXT PRIMARY KEY REFERENCES orders(id), due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(due);
CREATE TABLE IF NOT EXISTS offers (
  id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
  rider_id TEXT NOT NULL REFERENCES actors(id), created REAL NOT NULL,
  expires REAL NOT NULL, state TEXT NOT NULL CHECK(state IN ('OPEN','EXPIRED','ACCEPTED','CANCELLED')),
  distance_km REAL NOT NULL, radius_km REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON offers(order_id) WHERE state='OPEN';
CREATE UNIQUE INDEX IF NOT EXISTS one_winner ON offers(order_id) WHERE state='ACCEPTED';
CREATE INDEX IF NOT EXISTS reservations ON offers(rider_id,state,expires);
CREATE INDEX IF NOT EXISTS history ON offers(order_id,created);
-- Independent final barriers, even if a future handler forgets the normal checks.
CREATE TRIGGER IF NOT EXISTS assignment_guard BEFORE UPDATE OF rider_id ON orders
WHEN new.rider_id IS NOT NULL AND new.rider_id IS NOT old.rider_id BEGIN
  SELECT RAISE(ABORT,'invalid assignment') WHERE old.rider_id IS NOT NULL
    OR old.status!='READY' OR new.status!='READY' OR NOT EXISTS (
      SELECT 1 FROM offers WHERE order_id=old.id AND rider_id=new.rider_id AND state='ACCEPTED');
  SELECT RAISE(ABORT,'capacity exceeded') WHERE
    (SELECT count(*) FROM orders WHERE rider_id=new.rider_id AND status IN ('READY','PICKED_UP'))
      >= (SELECT capacity FROM actors WHERE id=new.rider_id);
END;
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL REFERENCES orders(id),
  kind TEXT NOT NULL, occurred REAL NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_feed ON events(order_id,seq);
PRAGMA user_version=1;
