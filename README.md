# byte&bite — Next-Gen Online Food Delivery Platform

A full-stack online food delivery platform built with **Python + Flask**, **Boto3**, **HTML5/CSS3/JavaScript**, and designed for **Amazon EC2**, **Amazon DynamoDB**, **AWS IAM Roles & Instance Profiles**, and **Amazon SNS**.

Runs out of the box locally in **Local Demo Mode** (persistent JSON storage in `instance/demo_data.json` + local SNS simulation), and switches seamlessly to **AWS Live Mode** on EC2 with an attached IAM Instance Profile—with zero hardcoded AWS credentials.

**Live Interactive Demo:** https://eswarprasad6346-rgb.github.io/byte-and-bite/

---

## Screenshots

### Homepage & Discovery
![byte&bite Homepage](docs/screenshots/01_homepage.png)

### Restaurant Menu & Slide-Over Bag Drawer (Live GST Math)
![Restaurant Menu and Bag Drawer](docs/screenshots/02_restaurant_menu_bag.png)

### Live 5-Step Order Tracker, Rider Dispatch & Receipt
![Order Tracker Detail](docs/screenshots/03_order_tracker.png)

### Partner & Cloud Operations Console (CRUD & DynamoDB Schema)
![Partner Console](docs/screenshots/04_partner_console.png)

### Amazon SNS Alert Feed & JSON Payloads
![Amazon SNS Alert Feed](docs/screenshots/05_sns_alerts.png)

### Mobile Responsive View
<p align="center">
  <img src="docs/screenshots/06_mobile_home.png" alt="byte&bite Mobile Homepage" width="320" />
</p>

---

## 1. Problem Statement

**byte&bite:** *Next-Gen Online Food Delivery Platform Powered by Flask and AWS EC2, DynamoDB, IAM, and SNS.*

Modern local food delivery requires low-latency browsing across kitchens and menus, reliable cart and order state persistence, role-based partner operations (menu & order fulfillment CRUD), and instant event-driven notifications throughout the order lifecycle.

---

## 2. Key Features

- **Customer Discovery & Ordering**
  - Editorial homepage with live search, cuisine filters, featured kitchens, promo tickets, and trending dishes.
  - Full filterable restaurant directory (`/restaurants`) with search, cuisine, open-now filter, and sorting (featured, rating, ETA, fee).
  - Detailed restaurant menus (`/restaurant/<id>`) with dietary badges (veg/non-veg, spicy, bestseller), search, veg-only toggle, calorie/prep metadata, and customer reviews with live rating recalculation.
  - Persistent slide-over bag drawer + dedicated checkout page (`/cart`) with single-restaurant cart guard, promo codes (`BYTE20`, `FIRSTBITE`, `FREEDEL`), address picker, rider tip selector, payment options (`UPI`, `Card`, `Cash on Delivery`), and 5% GST calculation.
- **Live Order Tracking & SNS Events**
  - Orders listing (`/orders`) with status filters and one-click **Reorder**.
  - Dedicated tracker (`/orders/<order_id>`) with 5-stage visual progress bar (`Placed → Confirmed → Preparing → Out for Delivery → Delivered`), assigned rider card, status history timeline, eligible order cancellation, milestone simulator, itemized receipt, and per-order SNS alert feed.
- **Authentication & Role-Based Access**
  - Salted password hashing (`Werkzeug`), HTTP-only session cookies, customer registration, login, logout, and saved addresses.
  - Quick demo account autofill inside the Sign-in modal:
    - **Customer:** `ananya@bytebite.app` / `Customer@123`
    - **Partner:** `partner@bytebite.app` / `Partner@123`
    - **Admin:** `admin@bytebite.app` / `Admin@123`
- **Partner & Cloud Operations Console (`/partner`)**
  - KPI summary (revenue, active orders, open kitchens, SNS alerts).
  - **Live Orders** fulfillment table with status dropdown & SNS dispatch triggers.
  - **Menu CRUD** (add dish, toggle availability, delete dish).
  - **Restaurants CRUD** (add kitchen, toggle open/closed, delete kitchen + cascading menu cleanup).
  - **AWS & DynamoDB** table schema and runtime configuration inspector.
- **Amazon SNS Alert Feed & Cloud Status (`/notifications`)**
  - Displays live runtime mode (`AWS Live` vs `Local Demo`), active region, SNS topic ARN, and EC2/DynamoDB status.
  - Inspect full SNS payloads (`MessageId`, `MessageAttributes`, recipient, channel, status).
  - Trigger a **Test SNS Alert** directly from the console.

---

## 3. Technology Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.12, Flask 3, Gunicorn, Werkzeug |
| AWS SDK | Boto3 & Botocore (default credential provider chain) |
| Frontend | HTML5, Vanilla CSS3, Vanilla JavaScript |
| Database | Amazon DynamoDB (7 tables) / Local JSON (`instance/demo_data.json`) |
| Cloud Hosting | Amazon EC2 (Ubuntu + systemd + Nginx) |
| Access Management | AWS IAM Role & EC2 Instance Profile (least privilege) |
| Notifications | Amazon SNS (`ORDER_*` & `TEST_ALERT` events) |

---

## 4. Project Folder Structure

```text
byte-and-bite/
├── app.py                      # Single-file Flask backend (routes, REST APIs, DynamoDB/JSON store, SNS)
├── requirements.txt            # Python dependencies
├── .env.example                # Non-secret environment configuration template
├── .gitignore
├── README.md
├── aws/
│   ├── iam-policy.json         # Least-privilege IAM policy for EC2 instance profile
│   └── setup_aws.sh            # AWS CLI script to create DynamoDB tables & SNS topic
├── deploy/
│   ├── byte-and-bite.service   # systemd service unit for EC2
│   └── nginx.conf              # Nginx reverse proxy config for EC2
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── restaurants.html
│   ├── restaurant.html
│   ├── cart.html
│   ├── orders.html
│   ├── order_detail.html
│   ├── partner.html
│   ├── notifications.html
│   └── error.html
├── static/
│   ├── css/style.css
│   ├── js/script.js
│   └── images/                 # Curated editorial food photography
└── instance/
    └── demo_data.json          # Auto-created persistent Local Demo Mode database
```

---

## 5. Application Architecture

```text
Customer / Partner Browser
        │  HTTP / HTTPS
        ▼
Nginx Reverse Proxy (EC2 :80/:443)
        │
        ▼
Gunicorn + Flask (app.py :5000)
        ├── Boto3 (EC2 IAM Instance Profile — no hardcoded keys)
        │      ├──► Amazon DynamoDB (users, restaurants, menu_items, orders, reviews, notifications, carts)
        │      └──► Amazon SNS Topic (bytebite-order-events → Email/SMS/SQS subscribers)
        └── Local Demo Mode Fallback (when APP_MODE=demo or AWS unavailable)
               ├──► instance/demo_data.json (atomic thread-safe writes)
               └──► Local SNS simulator (logged + stored in demo_data.json)
```

---

## 6. DynamoDB Table Design

| Table Name | Partition Key | Sort Key | Global Secondary Index |
| --- | --- | --- | --- |
| `bytebite_users` | `user_id` (S) | — | `email-index` (`email` S) |
| `bytebite_restaurants` | `restaurant_id` (S) | — | — |
| `bytebite_menu_items` | `restaurant_id` (S) | `item_id` (S) | — |
| `bytebite_orders` | `order_id` (S) | — | `user_id-index` (`user_id` S, `created_at` S) |
| `bytebite_reviews` | `restaurant_id` (S) | `review_id` (S) | — |
| `bytebite_notifications` | `notification_id` (S) | — | — |
| `bytebite_carts` | `cart_id` (S) | — | — |

Provision all tables + SNS topic automatically with:

```bash
chmod +x aws/setup_aws.sh
AWS_REGION=ap-south-1 ./aws/setup_aws.sh
```

---

## 7. IAM Role & Security Model

- **Zero hardcoded credentials:** `app.py` never contains `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY`.
- Uses **Boto3's default credential provider chain**, automatically picking up the attached **EC2 IAM Instance Profile**.
- Attach [`aws/iam-policy.json`](aws/iam-policy.json) (replace `<ACCOUNT_ID>` with your AWS account ID) to an IAM role named e.g. `ByteBiteEC2Role`, trusted by `ec2.amazonaws.com`, and attach that role to your EC2 instance.
- Permissions are strictly scoped to DynamoDB item operations on the 7 `bytebite_*` tables and `sns:Publish` on `bytebite-order-events`.

---

## 8. Amazon SNS Configuration

1. Create a standard SNS topic named `bytebite-order-events` (done automatically by `aws/setup_aws.sh`).
2. Add subscriptions (Email, SMS, or SQS) and confirm the subscription link.
3. Export the non-secret `SNS_TOPIC_ARN` in `.env` on EC2.
4. Events emitted by `app.py`:
   - `ORDER_PLACED`
   - `ORDER_CONFIRMED`
   - `ORDER_PREPARING`
   - `ORDER_OUT_FOR_DELIVERY`
   - `ORDER_DELIVERED`
   - `ORDER_CANCELLED`
   - `TEST_ALERT`

---

## 9. Local Installation & Execution

```bash
cd byte-and-bite
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

Open `http://127.0.0.1:5000` in your browser. Data persists across restarts in `instance/demo_data.json`.

---

## 10. Environment Variables (Non-Secret Only)

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_MODE` | `auto` | `auto`, `aws`, or `demo` |
| `HOST` | `127.0.0.1` | Bind host (`0.0.0.0` if direct, `127.0.0.1` behind Nginx) |
| `PORT` | `5000` | Server port |
| `FLASK_SECRET_KEY` | auto-generated | Strong random session key for production |
| `AWS_REGION` | `ap-south-1` | Target AWS region |
| `DYNAMODB_*_TABLE` | `bytebite_*` | Override individual DynamoDB table names |
| `SNS_TOPIC_ARN` | `""` | Target Amazon SNS topic ARN |

---

## 11. Amazon EC2 Deployment Steps

1. Launch an Ubuntu 22.04/24.04 EC2 instance (`t3.small` recommended).
2. Security Group inbound rules: allow **SSH (22)** from your IP, **HTTP (80)**, and **HTTPS (443)**.
3. Attach the **`ByteBiteEC2Role`** IAM Instance Profile (using `aws/iam-policy.json`).
4. Run `aws/setup_aws.sh` from a deployer machine to create the 7 DynamoDB tables and SNS topic.
5. On the EC2 instance:
   ```bash
   sudo apt-get update && sudo apt-get install -y python3-venv nginx git
   # Clone or copy byte-and-bite into /home/ubuntu/byte-and-bite
   cd /home/ubuntu/byte-and-bite
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   # Edit .env: set APP_MODE=aws, AWS_REGION, SNS_TOPIC_ARN, and strong FLASK_SECRET_KEY
   ```
6. Install systemd & Nginx configs:
   ```bash
   sudo cp deploy/byte-and-bite.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now byte-and-bite
   sudo cp deploy/nginx.conf /etc/nginx/sites-available/byte-and-bite
   sudo ln -sf /etc/nginx/sites-available/byte-and-bite /etc/nginx/sites-enabled/
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t && sudo systemctl reload nginx
   ```
7. Verify `http://<EC2_PUBLIC_IP>/api/health` shows `"mode": "aws"` and `"sns_configured": true`.

---

## 12. Verification & Testing Notes

- Local Demo Mode supports full end-to-end testing of browsing, filtering, bag/promo math, checkout, order lifecycle transitions, cancellation, reorder, partner CRUD, review submission, SNS alert simulation, and persistence across restarts.
- Real AWS EC2 / DynamoDB / IAM / SNS resources must be provisioned in your AWS account (`aws/setup_aws.sh` + IAM Instance Profile) before switching `APP_MODE=aws`.
