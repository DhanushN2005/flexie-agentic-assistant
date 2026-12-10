const express = require("express");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");

const app = express();
const PORT = process.env.PORT || 3000;
const ROOT = __dirname;
const DATA_DIR = path.join(ROOT, "data");
const DB_FILE = path.join(DATA_DIR, "db.json");
const RESTAURANTS_FILE = path.join(DATA_DIR, "restaurants.json");

app.use(express.json());
app.use(express.static(path.join(ROOT, "public")));

// ---------- storage ----------
function readJSON(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return fallback;
  }
}

function writeJSON(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(data, null, 2));
}

let db = readJSON(DB_FILE, { users: [], sessions: {}, orders: [] });
function saveDB() {
  writeJSON(DB_FILE, db);
}

const restaurants = readJSON(RESTAURANTS_FILE, []);
const restaurantIndex = new Map(restaurants.map((r) => [r.id, r]));
const menuItemIndex = new Map();
for (const r of restaurants) {
  for (const m of r.menu) menuItemIndex.set(m.id, { restaurantId: r.id, item: m });
}

// ---------- auth helpers ----------
function hashPassword(password, salt) {
  salt = salt || crypto.randomBytes(16).toString("hex");
  const hash = crypto.scryptSync(password, salt, 64).toString("hex");
  return { salt, hash };
}

function verifyPassword(password, salt, hash) {
  const candidate = crypto.scryptSync(password, salt, 64).toString("hex");
  const a = Buffer.from(candidate, "hex");
  const b = Buffer.from(hash, "hex");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function createSession(userId) {
  const token = crypto.randomBytes(32).toString("hex");
  db.sessions[token] = { userId, createdAt: Date.now() };
  saveDB();
  return token;
}

function getUser(req) {
  const header = req.headers.authorization || "";
  const token = header.startsWith("Bearer ") ? header.slice(7) : null;
  if (!token) return null;
  const session = db.sessions[token];
  if (!session) return null;
  const user = db.users.find((u) => u.id === session.userId);
  return user || null;
}

function publicUser(u) {
  return { id: u.id, name: u.name, email: u.email, createdAt: u.createdAt };
}

function requireAuth(req, res, next) {
  const user = getUser(req);
  if (!user) return res.status(401).json({ error: "Please log in to continue." });
  req.user = user;
  next();
}

// ---------- validation ----------
function validEmail(email) {
  return typeof email === "string" && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim());
}

// ---------- auth routes ----------
app.post("/api/auth/signup", (req, res) => {
  const { name, email, password } = req.body || {};
  if (!name || !name.trim() || name.trim().length < 2) {
    return res.status(400).json({ error: "Please enter your name (at least 2 characters)." });
  }
  if (!validEmail(email)) return res.status(400).json({ error: "Please enter a valid email address." });
  if (!password || password.length < 6) {
    return res.status(400).json({ error: "Password must be at least 6 characters." });
  }
  const normalized = email.trim().toLowerCase();
  if (db.users.some((u) => u.email === normalized)) {
    return res.status(409).json({ error: "An account with this email already exists. Try logging in." });
  }
  const { salt, hash } = hashPassword(password);
  const user = {
    id: "u" + crypto.randomBytes(8).toString("hex"),
    name: name.trim(),
    email: normalized,
    salt,
    passwordHash: hash,
    createdAt: Date.now(),
  };
  db.users.push(user);
  const token = createSession(user.id);
  saveDB();
  res.status(201).json({ token, user: publicUser(user) });
});

app.post("/api/auth/login", (req, res) => {
  const { email, password } = req.body || {};
  if (!validEmail(email) || !password) {
    return res.status(400).json({ error: "Enter your email and password." });
  }
  const normalized = email.trim().toLowerCase();
  const user = db.users.find((u) => u.email === normalized);
  if (!user || !verifyPassword(password, user.salt, user.passwordHash)) {
    return res.status(401).json({ error: "Incorrect email or password." });
  }
  const token = createSession(user.id);
  res.json({ token, user: publicUser(user) });
});

app.post("/api/auth/logout", (req, res) => {
  const header = req.headers.authorization || "";
  const token = header.startsWith("Bearer ") ? header.slice(7) : null;
  if (token) {
    delete db.sessions[token];
    saveDB();
  }
  res.json({ ok: true });
});

app.get("/api/auth/me", (req, res) => {
  const user = getUser(req);
  if (!user) return res.status(401).json({ error: "Not logged in." });
  res.json({ user: publicUser(user) });
});

// ---------- restaurants ----------
app.get("/api/restaurants", (req, res) => {
  const { q = "", cuisine = "", sort = "" } = req.query;
  const query = String(q).trim().toLowerCase();
  let list = restaurants.map((r) => {
    const { menu, ...rest } = r;
    return { ...rest, itemCount: menu.length };
  });
  if (query) {
    list = list.filter(
      (r) =>
        r.name.toLowerCase().includes(query) ||
        r.cuisine.some((c) => c.toLowerCase().includes(query)) ||
        r.menu.some((m) => m.name.toLowerCase().includes(query))
    );
  }
  if (cuisine) {
    list = list.filter((r) => r.cuisine.some((c) => c.toLowerCase() === cuisine.toLowerCase()));
  }
  if (sort === "rating") list.sort((a, b) => b.rating - a.rating);
  else if (sort === "deliveryTime") list.sort((a, b) => a.deliveryTime - b.deliveryTime);
  else if (sort === "priceForTwo") list.sort((a, b) => a.priceForTwo - b.priceForTwo);
  res.json({ restaurants: list });
});

app.get("/api/restaurants/:id", (req, res) => {
  const r = restaurantIndex.get(req.params.id);
  if (!r) return res.status(404).json({ error: "Restaurant not found." });
  res.json({ restaurant: r });
});

// ---------- orders ----------
function computeTotals(items) {
  const subtotal = items.reduce((sum, it) => sum + it.price * it.qty, 0);
  const deliveryFee = subtotal >= 499 ? 0 : 40;
  const taxes = Math.round(subtotal * 0.05);
  const discount = subtotal >= 999 ? Math.round(subtotal * 0.1) : 0;
  const total = subtotal + deliveryFee + taxes - discount;
  return { subtotal, deliveryFee, taxes, discount, total };
}

function orderStatus(order) {
  const elapsed = Date.now() - order.placedAt;
  const stages = [
    { key: "confirmed", label: "Order Confirmed", at: 0 },
    { key: "preparing", label: "Being Prepared", at: 30_000 },
    { key: "out", label: "Out for Delivery", at: 90_000 },
    { key: "delivered", label: "Delivered", at: 180_000 },
  ];
  let current = stages[0];
  for (const s of stages) if (elapsed >= s.at) current = s;
  return { key: current.key, label: current.label };
}

app.post("/api/orders", requireAuth, (req, res) => {
  const { restaurantId, items, address, payment } = req.body || {};
  const restaurant = restaurantIndex.get(restaurantId);
  if (!restaurant) return res.status(400).json({ error: "Unknown restaurant." });
  if (!Array.isArray(items) || items.length === 0) {
    return res.status(400).json({ error: "Your cart is empty." });
  }
  if (!address || !address.fullName || !address.line1 || !address.city || !address.pincode || !address.phone) {
    return res.status(400).json({ error: "Please fill in all delivery address fields." });
  }
  if (!/^\d{10}$/.test(String(address.phone).replace(/\s+/g, ""))) {
    return res.status(400).json({ error: "Phone number must be 10 digits." });
  }
  if (!/^\d{6}$/.test(String(address.pincode).trim())) {
    return res.status(400).json({ error: "Pincode must be 6 digits." });
  }
  if (!payment || !["card", "upi", "cod"].includes(payment.method)) {
    return res.status(400).json({ error: "Choose a payment method." });
  }
  if (payment.method === "card") {
    const num = String(payment.cardNumber || "").replace(/\s+/g, "");
    if (!/^\d{16}$/.test(num)) return res.status(400).json({ error: "Card number must be 16 digits." });
    if (!/^\d{2}\/\d{2}$/.test(String(payment.expiry || ""))) {
      return res.status(400).json({ error: "Expiry must be in MM/YY format." });
    }
    if (!/^\d{3}$/.test(String(payment.cvv || ""))) return res.status(400).json({ error: "CVV must be 3 digits." });
  }
  if (payment.method === "upi" && !/^[\w.\-]{2,}@[a-z]{2,}$/i.test(String(payment.upiId || ""))) {
    return res.status(400).json({ error: "Enter a valid UPI ID (e.g. name@upi)." });
  }

  const normalizedItems = [];
  for (const raw of items) {
    const entry = menuItemIndex.get(raw.id);
    if (!entry || entry.restaurantId !== restaurantId) {
      return res.status(400).json({ error: "Cart contains an item that is no longer on the menu." });
    }
    const qty = Math.floor(Number(raw.qty));
    if (!qty || qty < 1 || qty > 20) {
      return res.status(400).json({ error: `Invalid quantity for ${entry.item.name}.` });
    }
    normalizedItems.push({
      id: entry.item.id,
      name: entry.item.name,
      price: entry.item.price,
      qty,
      emoji: entry.item.emoji,
    });
  }

  const totals = computeTotals(normalizedItems);
  const paymentLabel =
    payment.method === "card"
      ? `Card ending ****${String(payment.cardNumber).replace(/\s+/g, "").slice(-4)}`
      : payment.method === "upi"
        ? `UPI - ${payment.upiId}`
        : "Cash on Delivery";

  const order = {
    id: "ORD" + Date.now().toString(36).toUpperCase() + crypto.randomInt(100, 999),
    userId: req.user.id,
    restaurantId,
    restaurantName: restaurant.name,
    restaurantEmoji: restaurant.emoji,
    items: normalizedItems,
    totals,
    address: {
      fullName: String(address.fullName).trim(),
      phone: String(address.phone).trim(),
      line1: String(address.line1).trim(),
      line2: String(address.line2 || "").trim(),
      city: String(address.city).trim(),
      pincode: String(address.pincode).trim(),
    },
    payment: { method: payment.method, label: paymentLabel },
    placedAt: Date.now(),
  };
  db.orders.push(order);
  saveDB();
  res.status(201).json({ order: { ...order, status: orderStatus(order) } });
});

app.get("/api/orders", requireAuth, (req, res) => {
  const orders = db.orders
    .filter((o) => o.userId === req.user.id)
    .sort((a, b) => b.placedAt - a.placedAt)
    .map((o) => ({ ...o, status: orderStatus(o) }));
  res.json({ orders });
});

app.get("/api/orders/:id", requireAuth, (req, res) => {
  const order = db.orders.find((o) => o.id === req.params.id && o.userId === req.user.id);
  if (!order) return res.status(404).json({ error: "Order not found." });
  res.json({ order: { ...order, status: orderStatus(order) } });
});

// SPA fallback
app.get(/^\/(?!api\/).*/, (req, res) => {
  res.sendFile(path.join(ROOT, "public", "index.html"));
});

app.listen(PORT, () => {
  console.log(`Foodify running at http://localhost:${PORT}`);
});
