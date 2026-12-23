"""byte&bite — Next-Gen Online Food Delivery Platform.

Single-file Flask backend integrated with AWS DynamoDB, Amazon SNS,
IAM Role / Instance Profile authentication (via Boto3 default credential chain),
and EC2 deployment readiness, with a persistent Local Demo Mode fallback
stored in instance/demo_data.json.
"""

from __future__ import annotations

import copy
import datetime as dt
import decimal
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import urllib.request
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Paths & Environment Configuration (non-secret values only)
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
DEMO_DATA_PATH = INSTANCE_DIR / "demo_data.json"
SECRET_KEY_PATH = INSTANCE_DIR / ".secret_key"

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("bytebite")


def _load_secret_key() -> str:
    env_key = os.getenv("FLASK_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    if SECRET_KEY_PATH.exists():
        stored = SECRET_KEY_PATH.read_text(encoding="utf-8").strip()
        if len(stored) >= 32:
            return stored
    generated = secrets.token_hex(32)
    SECRET_KEY_PATH.write_text(generated, encoding="utf-8")
    try:
        os.chmod(SECRET_KEY_PATH, 0o600)
    except OSError:
        pass
    return generated


AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "ap-south-1")).strip() or "ap-south-1"
REQUESTED_MODE = os.getenv("APP_MODE", "auto").strip().lower()
if REQUESTED_MODE not in {"auto", "aws", "demo"}:
    REQUESTED_MODE = "auto"

SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()

TABLE_NAMES = {
    "users": os.getenv("DYNAMODB_USERS_TABLE", "bytebite_users").strip(),
    "restaurants": os.getenv("DYNAMODB_RESTAURANTS_TABLE", "bytebite_restaurants").strip(),
    "menu_items": os.getenv("DYNAMODB_MENU_TABLE", "bytebite_menu_items").strip(),
    "orders": os.getenv("DYNAMODB_ORDERS_TABLE", "bytebite_orders").strip(),
    "reviews": os.getenv("DYNAMODB_REVIEWS_TABLE", "bytebite_reviews").strip(),
    "notifications": os.getenv("DYNAMODB_NOTIFICATIONS_TABLE", "bytebite_notifications").strip(),
    "carts": os.getenv("DYNAMODB_CARTS_TABLE", "bytebite_carts").strip(),
}

ORDER_STATUSES = [
    "Placed",
    "Confirmed",
    "Preparing",
    "Out for Delivery",
    "Delivered",
]
ALL_ORDER_STATUSES = ORDER_STATUSES + ["Cancelled"]

PROMO_CODES = {
    "BYTE20": {
        "code": "BYTE20",
        "label": "20% off up to ₹150",
        "type": "percent",
        "value": 20,
        "max_discount": 150,
        "min_order": 399,
    },
    "FIRSTBITE": {
        "code": "FIRSTBITE",
        "label": "Flat ₹100 off your order",
        "type": "flat",
        "value": 100,
        "max_discount": 100,
        "min_order": 299,
    },
    "FREEDEL": {
        "code": "FREEDEL",
        "label": "Free delivery on any order",
        "type": "free_delivery",
        "value": 0,
        "max_discount": 99,
        "min_order": 0,
    },
}

DEFAULT_RIDERS = [
    {"name": "Rohan Kulkarni", "phone": "+91 98450 22190", "vehicle": "Ather 450X · KA-03-EV-4821"},
    {"name": "Meera Nair", "phone": "+91 98801 77432", "vehicle": "Ola S1 Pro · KA-01-EV-9104"},
    {"name": "Kabir Verma", "phone": "+91 97412 65018", "vehicle": "TVS iQube · KA-05-EV-3372"},
    {"name": "Aarav Shetty", "phone": "+91 99004 11856", "vehicle": "Honda Activa · KA-04-HZ-6120"},
]

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _to_ddb(value: Any) -> Any:
    """Convert floats recursively into Decimal for DynamoDB compatibility."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return decimal.Decimal(str(round(value, 2)))
    if isinstance(value, dict):
        return {k: _to_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_ddb(v) for v in value]
    return value


def _from_ddb(value: Any) -> Any:
    """Convert DynamoDB Decimals back into JSON-friendly int/float values."""
    if isinstance(value, decimal.Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: _from_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_ddb(v) for v in value]
    return value


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _sanitize_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "user_id": user["user_id"],
        "email": user["email"],
        "name": user["name"],
        "phone": user.get("phone", ""),
        "role": user.get("role", "customer"),
        "addresses": copy.deepcopy(user.get("addresses", [])),
        "created_at": user.get("created_at", ""),
    }


def _make_order_id() -> str:
    short = uuid.uuid4().hex[:6].upper()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%y%m%d")
    return f"BB-{stamp}-{short}"


def _calc_bill(
    items: List[Dict[str, Any]],
    delivery_fee_base: float,
    promo_code: Optional[str] = None,
    tip: float = 0.0,
) -> Dict[str, Any]:
    subtotal = round(sum(_safe_float(i["price"]) * _safe_int(i["quantity"], 1) for i in items), 2)
    if not items or subtotal <= 0:
        return {
            "subtotal": 0.0,
            "discount": 0.0,
            "delivery_fee": 0.0,
            "tax": 0.0,
            "tip": 0.0,
            "total": 0.0,
            "promo_code": "",
            "promo_label": "",
            "promo_error": "",
        }

    delivery_fee = round(max(0.0, delivery_fee_base), 2)
    discount = 0.0
    applied_code = ""
    promo_label = ""
    promo_error = ""

    code = (promo_code or "").strip().upper()
    if code:
        rule = PROMO_CODES.get(code)
        if not rule:
            promo_error = f"Promo code '{code}' is invalid. Try BYTE20, FIRSTBITE, or FREEDEL."
        elif subtotal < rule["min_order"]:
            promo_error = f"{code} requires a minimum order of ₹{rule['min_order']}."
        else:
            applied_code = code
            promo_label = rule["label"]
            if rule["type"] == "percent":
                discount = min(round(subtotal * rule["value"] / 100.0, 2), float(rule["max_discount"]))
            elif rule["type"] == "flat":
                discount = min(float(rule["value"]), subtotal)
            elif rule["type"] == "free_delivery":
                delivery_fee = 0.0

    taxable = max(0.0, subtotal - discount)
    tax = round(taxable * 0.05, 2)  # 5% GST for restaurant food delivery
    clean_tip = round(max(0.0, min(tip, 500.0)), 2)
    total = round(taxable + delivery_fee + tax + clean_tip, 2)

    return {
        "subtotal": subtotal,
        "discount": discount,
        "delivery_fee": delivery_fee,
        "tax": tax,
        "tip": clean_tip,
        "total": total,
        "promo_code": applied_code,
        "promo_label": promo_label,
        "promo_error": promo_error,
    }


def _detect_ec2_instance_id() -> Optional[str]:
    """Safely check EC2 IMDSv2 for instance ID with a very short timeout."""
    if os.getenv("DISABLE_IMDS_CHECK", "").lower() == "true":
        return None
    if REQUESTED_MODE == "demo":
        return None
    try:
        token_req = urllib.request.Request(
            "http://169.254.169.254/latest/api/token",
            method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
        )
        with urllib.request.urlopen(token_req, timeout=0.4) as resp:
            token = resp.read().decode("utf-8").strip()
        id_req = urllib.request.Request(
            "http://169.254.169.254/latest/meta-data/instance-id",
            headers={"X-aws-ec2-metadata-token": token},
        )
        with urllib.request.urlopen(id_req, timeout=0.4) as resp:
            return resp.read().decode("utf-8").strip()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Realistic Domain Seed Data for byte&bite
# ---------------------------------------------------------------------------

def build_seed_data() -> Dict[str, Any]:
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    def ts(minutes_ago: int) -> str:
        return (now - dt.timedelta(minutes=minutes_ago)).isoformat()

    users = [
        {
            "user_id": "usr_ananya",
            "email": "ananya@bytebite.app",
            "name": "Ananya Sharma",
            "phone": "+91 98450 11223",
            "role": "customer",
            "password_hash": generate_password_hash("Customer@123"),
            "addresses": [
                {
                    "id": "addr_home",
                    "label": "Home",
                    "line": "42, 12th Main Road, HAL 2nd Stage, Indiranagar",
                    "city": "Bengaluru",
                    "pincode": "560038",
                },
                {
                    "id": "addr_work",
                    "label": "Work",
                    "line": "Tower B, 5th Floor, Embassy GolfLinks, Domlur",
                    "city": "Bengaluru",
                    "pincode": "560071",
                },
            ],
            "created_at": ts(4320),
        },
        {
            "user_id": "usr_partner",
            "email": "partner@bytebite.app",
            "name": "Vikram Rao",
            "phone": "+91 98802 44556",
            "role": "partner",
            "password_hash": generate_password_hash("Partner@123"),
            "addresses": [
                {
                    "id": "addr_kitchen",
                    "label": "Kitchen HQ",
                    "line": "100 Feet Road, Indiranagar",
                    "city": "Bengaluru",
                    "pincode": "560038",
                }
            ],
            "created_at": ts(10080),
        },
        {
            "user_id": "usr_admin",
            "email": "admin@bytebite.app",
            "name": "Priya Menon",
            "phone": "+91 99001 88990",
            "role": "admin",
            "password_hash": generate_password_hash("Admin@123"),
            "addresses": [
                {
                    "id": "addr_ops",
                    "label": "Cloud Ops Desk",
                    "line": "Koramangala 4th Block, Bengaluru",
                    "city": "Bengaluru",
                    "pincode": "560034",
                }
            ],
            "created_at": ts(20160),
        },
    ]

    restaurants = [
        {
            "restaurant_id": "rest_ember_crust",
            "name": "Ember & Crust",
            "slug": "ember-and-crust",
            "cuisine": "Wood-Fired Pizza",
            "tagline": "48-hour sourdough Neapolitan pies baked at 450°C",
            "description": "Every pie starts with naturally leavened Caputo 00 dough, crushed San Marzano DOP tomatoes, fresh buffalo mozzarella, and basil pulled from our terrace garden.",
            "address": "742, 12th Main, Indiranagar",
            "city": "Bengaluru",
            "rating": 4.8,
            "review_count": 312,
            "delivery_time_min": 24,
            "delivery_fee": 35,
            "min_order": 249,
            "price_tier": "₹₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_ember_crust.jpg",
            "tags": ["Italian", "Sourdough", "Wood-Fired", "Bestseller"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(120),
        },
        {
            "restaurant_id": "rest_spice_route",
            "name": "Spice Route Kitchen",
            "slug": "spice-route-kitchen",
            "cuisine": "North Indian",
            "tagline": "Slow-simmered gravies, smoky tandoor & flaky garlic naan",
            "description": "Regional classics reimagined with hand-ground single-origin spices, cultured butter, and charcoal-fired clay ovens for unmistakably rich aromas.",
            "address": "18, 80 Feet Road, Koramangala",
            "city": "Bengaluru",
            "rating": 4.9,
            "review_count": 548,
            "delivery_time_min": 28,
            "delivery_fee": 29,
            "min_order": 299,
            "price_tier": "₹₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_spice_route.jpg",
            "tags": ["North Indian", "Tandoor", "Bestseller", "Spicy"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(90),
        },
        {
            "restaurant_id": "rest_seoul_bowl",
            "name": "Seoul Bowl Co.",
            "slug": "seoul-bowl-co",
            "cuisine": "Korean & Asian",
            "tagline": "Crispy gochujang bowls, jammy eggs & house-pickled banchan",
            "description": "Bold Korean street flavors layered over warm short-grain rice with crisp double-fried chicken, house-fermented kimchi, and toasted sesame oils.",
            "address": "94, 27th Main, HSR Layout",
            "city": "Bengaluru",
            "rating": 4.7,
            "review_count": 264,
            "delivery_time_min": 22,
            "delivery_fee": 30,
            "min_order": 249,
            "price_tier": "₹₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_seoul_bowl.jpg",
            "tags": ["Korean", "Rice Bowls", "Spicy", "Quick Bite"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(150),
        },
        {
            "restaurant_id": "rest_smash_co",
            "name": "Smash & Co.",
            "slug": "smash-and-co",
            "cuisine": "Burgers & Fries",
            "tagline": "Lacy-edged double smash burgers on warm brioche",
            "description": "Prime seasoned patties seared hard on cast iron for crisp caramelized edges, layered with aged cheddar, house pickles, and rosemary truffle fries.",
            "address": "31, Church Street, MG Road",
            "city": "Bengaluru",
            "rating": 4.6,
            "review_count": 421,
            "delivery_time_min": 20,
            "delivery_fee": 25,
            "min_order": 199,
            "price_tier": "₹₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_smash_co.jpg",
            "tags": ["Burgers", "Fries", "Comfort Food", "Late Night"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(60),
        },
        {
            "restaurant_id": "rest_green_fork",
            "name": "The Green Fork",
            "slug": "the-green-fork",
            "cuisine": "Healthy & Bowls",
            "tagline": "Macro-balanced Mediterranean grain bowls & crisp falafel",
            "description": "Chef-crafted bowls built from roasted seasonal vegetables, whipped chickpea hummus, herb falafel, cold-pressed olive oil, and protein-rich grains.",
            "address": "11, Brookefield Main, Whitefield",
            "city": "Bengaluru",
            "rating": 4.8,
            "review_count": 197,
            "delivery_time_min": 26,
            "delivery_fee": 35,
            "min_order": 249,
            "price_tier": "₹₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_green_fork.jpg",
            "tags": ["Healthy", "High Protein", "Mediterranean", "Veg"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(180),
        },
        {
            "restaurant_id": "rest_matcha_bakes",
            "name": "Matcha & Bakehouse",
            "slug": "matcha-and-bakehouse",
            "cuisine": "Desserts & Cafe",
            "tagline": "Belgian chocolate layers, laminated croissants & ceremonial matcha",
            "description": "Small-batch patisserie baked fresh every morning using French cultured butter, single-estate cacao, and Uji ceremonial matcha whisked to order.",
            "address": "56, 4th Block, Jayanagar",
            "city": "Bengaluru",
            "rating": 4.9,
            "review_count": 389,
            "delivery_time_min": 18,
            "delivery_fee": 20,
            "min_order": 149,
            "price_tier": "₹",
            "is_open": True,
            "is_veg_friendly": True,
            "featured": True,
            "image_url": "/static/images/rest_matcha_bakes.jpg",
            "tags": ["Desserts", "Bakery", "Coffee", "Bestseller"],
            "owner_id": "usr_partner",
            "created_at": ts(14400),
            "updated_at": ts(30),
        },
    ]

    menu_items = [
        # Ember & Crust
        {"restaurant_id": "rest_ember_crust", "item_id": "itm_ec_01", "name": "Margherita DOP", "category": "Wood-Fired Pizzas", "description": "San Marzano tomato sauce, buffalo mozzarella, sweet basil, extra-virgin olive oil.", "price": 449, "original_price": 499, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 720, "prep_time_min": 14, "image_url": "/static/images/rest_ember_crust.jpg"},
        {"restaurant_id": "rest_ember_crust", "item_id": "itm_ec_02", "name": "Diavola Calabrian Chili", "category": "Wood-Fired Pizzas", "description": "Crispy pepperoni, Calabrian chili honey, smoked scamorza, blistered sourdough crust.", "price": 569, "original_price": 0, "is_veg": False, "is_spicy": True, "is_bestseller": True, "is_available": True, "calories": 890, "prep_time_min": 15, "image_url": "/static/images/rest_ember_crust.jpg"},
        {"restaurant_id": "rest_ember_crust", "item_id": "itm_ec_03", "name": "Truffle Funghi Bianco", "category": "Wood-Fired Pizzas", "description": "Wild roasted mushrooms, thyme ricotta cream, black truffle oil, aged parmesan.", "price": 529, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 780, "prep_time_min": 15, "image_url": "/static/images/rest_ember_crust.jpg"},
        {"restaurant_id": "rest_ember_crust", "item_id": "itm_ec_04", "name": "Burrata & Pesto Flatbread", "category": "Sides & Starters", "description": "Creamy Pugliese burrata over charred garlic bread with basil pine-nut pesto.", "price": 329, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 480, "prep_time_min": 10, "image_url": "/static/images/rest_ember_crust.jpg"},
        {"restaurant_id": "rest_ember_crust", "item_id": "itm_ec_05", "name": "Sparkling Blood Orange Soda", "category": "Beverages", "description": "Cold-pressed Sicilian blood orange infused with sparkling mineral water and rosemary.", "price": 149, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 95, "prep_time_min": 4, "image_url": "/static/images/hero_feast.jpg"},

        # Spice Route Kitchen
        {"restaurant_id": "rest_spice_route", "item_id": "itm_sr_01", "name": "Old Delhi Butter Chicken", "category": "Signature Curries", "description": "Charcoal-grilled chicken thighs simmered in velvety tomato makhani gravy with kasuri methi.", "price": 469, "original_price": 519, "is_veg": False, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 640, "prep_time_min": 18, "image_url": "/static/images/rest_spice_route.jpg"},
        {"restaurant_id": "rest_spice_route", "item_id": "itm_sr_02", "name": "Smoky Paneer Tikka Skewers", "category": "Tandoor Starters", "description": "Cottage cheese cubes marinated in hung curd, Kashmiri chili, and roasted with peppers.", "price": 349, "original_price": 0, "is_veg": True, "is_spicy": True, "is_bestseller": True, "is_available": True, "calories": 410, "prep_time_min": 14, "image_url": "/static/images/rest_spice_route.jpg"},
        {"restaurant_id": "rest_spice_route", "item_id": "itm_sr_03", "name": "Saffron Dum Basmati Rice", "category": "Rice & Breads", "description": "Aged long-grain basmati gently steamed with saffron threads, crispy shallots, and cardamom.", "price": 239, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 380, "prep_time_min": 10, "image_url": "/static/images/rest_spice_route.jpg"},
        {"restaurant_id": "rest_spice_route", "item_id": "itm_sr_04", "name": "Garlic Butter Tandoori Naan", "category": "Rice & Breads", "description": "Hand-stretched clay oven flatbread brushed with roasted garlic butter and cilantro.", "price": 89, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 260, "prep_time_min": 6, "image_url": "/static/images/rest_spice_route.jpg"},
        {"restaurant_id": "rest_spice_route", "item_id": "itm_sr_05", "name": "Dal Makhani 24-Hour", "category": "Signature Curries", "description": "Whole black lentils slow-cooked overnight with white butter, ginger juliennes, and cream.", "price": 359, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 520, "prep_time_min": 12, "image_url": "/static/images/rest_spice_route.jpg"},

        # Seoul Bowl Co.
        {"restaurant_id": "rest_seoul_bowl", "item_id": "itm_sb_01", "name": "Crispy Gochujang Chicken Bowl", "category": "Signature Bowls", "description": "Double-fried chicken glazed in sweet-spicy gochujang over rice with jammy egg & avocado.", "price": 419, "original_price": 469, "is_veg": False, "is_spicy": True, "is_bestseller": True, "is_available": True, "calories": 690, "prep_time_min": 14, "image_url": "/static/images/rest_seoul_bowl.jpg"},
        {"restaurant_id": "rest_seoul_bowl", "item_id": "itm_sb_02", "name": "Charred Tofu Bibimbap", "category": "Signature Bowls", "description": "Sesame-glazed tofu, sautéed spinach, julienned carrots, pickled daikon, chili crunch.", "price": 379, "original_price": 0, "is_veg": True, "is_spicy": True, "is_bestseller": True, "is_available": True, "calories": 560, "prep_time_min": 12, "image_url": "/static/images/rest_seoul_bowl.jpg"},
        {"restaurant_id": "rest_seoul_bowl", "item_id": "itm_sb_03", "name": "Korean Honey Garlic Wings (6pc)", "category": "Small Plates", "description": "Ultra-crispy wings tossed in caramelized soy garlic glaze and toasted sesame seeds.", "price": 329, "original_price": 0, "is_veg": False, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 540, "prep_time_min": 14, "image_url": "/static/images/rest_seoul_bowl.jpg"},
        {"restaurant_id": "rest_seoul_bowl", "item_id": "itm_sb_04", "name": "Kimchi Scallion Dumplings", "category": "Small Plates", "description": "Pan-seared gyoza stuffed with aged house kimchi, shiitake, and sweet chili soy dip.", "price": 259, "original_price": 0, "is_veg": True, "is_spicy": True, "is_bestseller": False, "is_available": True, "calories": 340, "prep_time_min": 10, "image_url": "/static/images/rest_seoul_bowl.jpg"},
        {"restaurant_id": "rest_seoul_bowl", "item_id": "itm_sb_05", "name": "Yuzu Ginger Cooler", "category": "Beverages", "description": "Bright Japanese yuzu citrus balanced with fresh muddled ginger and tonic sparkle.", "price": 159, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 110, "prep_time_min": 3, "image_url": "/static/images/hero_feast.jpg"},

        # Smash & Co.
        {"restaurant_id": "rest_smash_co", "item_id": "itm_sm_01", "name": "Classic Double Smash Burger", "category": "Smash Burgers", "description": "Two lacy-edged patties, double aged cheddar, caramelized onions, dill pickles, house sauce.", "price": 369, "original_price": 399, "is_veg": False, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 790, "prep_time_min": 11, "image_url": "/static/images/rest_smash_co.jpg"},
        {"restaurant_id": "rest_smash_co", "item_id": "itm_sm_02", "name": "Crispy Truffle Mushroom Melt", "category": "Smash Burgers", "description": "Panko-crusted portobello patty, melted gruyère, black garlic aioli, toasted brioche.", "price": 339, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 650, "prep_time_min": 12, "image_url": "/static/images/rest_smash_co.jpg"},
        {"restaurant_id": "rest_smash_co", "item_id": "itm_sm_03", "name": "Nashville Hot Chicken Bun", "category": "Smash Burgers", "description": "Buttermilk fried tender brushed in cayenne chili oil with cool slaw and bread-and-butter pickles.", "price": 349, "original_price": 0, "is_veg": False, "is_spicy": True, "is_bestseller": False, "is_available": True, "calories": 720, "prep_time_min": 13, "image_url": "/static/images/rest_smash_co.jpg"},
        {"restaurant_id": "rest_smash_co", "item_id": "itm_sm_04", "name": "Parmesan Rosemary Truffle Fries", "category": "Fries & Sides", "description": "Hand-cut skin-on fries tossed in truffle sea salt, aged parmesan, and fresh herbs.", "price": 199, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 420, "prep_time_min": 8, "image_url": "/static/images/rest_smash_co.jpg"},
        {"restaurant_id": "rest_smash_co", "item_id": "itm_sm_05", "name": "Salted Caramel Thick Shake", "category": "Shakes", "description": "Small-batch vanilla bean gelato spun with burnt sea-salt caramel and crisp wafers.", "price": 219, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 490, "prep_time_min": 5, "image_url": "/static/images/rest_matcha_bakes.jpg"},

        # The Green Fork
        {"restaurant_id": "rest_green_fork", "item_id": "itm_gf_01", "name": "Mediterranean Falafel Harvest Bowl", "category": "Grain Bowls", "description": "Crispy herb falafel, whipped hummus, roasted sweet potato, pomegranate, farro & tahini.", "price": 389, "original_price": 429, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 540, "prep_time_min": 12, "image_url": "/static/images/rest_green_fork.jpg"},
        {"restaurant_id": "rest_green_fork", "item_id": "itm_gf_02", "name": "Sumac Grilled Chicken Protein Bowl", "category": "Grain Bowls", "description": "42g protein! Lemon-sumac chicken breast, quinoa tabbouleh, charred zucchini, tzatziki.", "price": 429, "original_price": 0, "is_veg": False, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 510, "prep_time_min": 14, "image_url": "/static/images/rest_green_fork.jpg"},
        {"restaurant_id": "rest_green_fork", "item_id": "itm_gf_03", "name": "Spicy Harissa Halloumi Salad", "category": "Salads", "description": "Golden seared halloumi, baby arugula, roasted chickpeas, avocado, honey harissa vinaigrette.", "price": 399, "original_price": 0, "is_veg": True, "is_spicy": True, "is_bestseller": False, "is_available": True, "calories": 460, "prep_time_min": 10, "image_url": "/static/images/rest_green_fork.jpg"},
        {"restaurant_id": "rest_green_fork", "item_id": "itm_gf_04", "name": "Whipped Hummus & Warm Za'atar Pita", "category": "Dips & Sides", "description": "Silky tahini hummus drizzled with estate olive oil and paired with wood-baked pita.", "price": 249, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 350, "prep_time_min": 6, "image_url": "/static/images/rest_green_fork.jpg"},
        {"restaurant_id": "rest_green_fork", "item_id": "itm_gf_05", "name": "Cold-Pressed Green Glow Juice", "category": "Beverages", "description": "Green apple, cucumber, celery, baby spinach, ginger root, and lemon squeeze.", "price": 179, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 120, "prep_time_min": 3, "image_url": "/static/images/rest_green_fork.jpg"},

        # Matcha & Bakehouse
        {"restaurant_id": "rest_matcha_bakes", "item_id": "itm_mb_01", "name": "70% Belgian Dark Truffle Cake Slice", "category": "Cakes & Tarts", "description": "Four decadent layers of dark chocolate sponge and silky ganache finished with flaky sea salt.", "price": 289, "original_price": 329, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 440, "prep_time_min": 5, "image_url": "/static/images/rest_matcha_bakes.jpg"},
        {"restaurant_id": "rest_matcha_bakes", "item_id": "itm_mb_02", "name": "Toasted Almond Butter Croissants (2pc)", "category": "Viennoiserie", "description": "27-layer laminated French butter pastry filled with vanilla almond frangipane.", "price": 249, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 520, "prep_time_min": 5, "image_url": "/static/images/rest_matcha_bakes.jpg"},
        {"restaurant_id": "rest_matcha_bakes", "item_id": "itm_mb_03", "name": "Classic Espresso Mascarpone Tiramisu", "category": "Cakes & Tarts", "description": "Savoiardi soaked in single-origin espresso, whipped mascarpone cream, Dutch cocoa dust.", "price": 269, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 380, "prep_time_min": 4, "image_url": "/static/images/rest_matcha_bakes.jpg"},
        {"restaurant_id": "rest_matcha_bakes", "item_id": "itm_mb_04", "name": "Iced Ceremonial Matcha Oat Latte", "category": "Coffee & Tea", "description": "Hand-whisked Uji ceremonial matcha layered gently over chilled barista oat milk.", "price": 229, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": True, "is_available": True, "calories": 140, "prep_time_min": 4, "image_url": "/static/images/rest_matcha_bakes.jpg"},
        {"restaurant_id": "rest_matcha_bakes", "item_id": "itm_mb_05", "name": "Hazelnut Praline Cold Brew", "category": "Coffee & Tea", "description": "18-hour slow-steeped Arabica cold brew lightly sweetened with roasted hazelnut cream.", "price": 199, "original_price": 0, "is_veg": True, "is_spicy": False, "is_bestseller": False, "is_available": True, "calories": 150, "prep_time_min": 3, "image_url": "/static/images/rest_matcha_bakes.jpg"},
    ]

    for item in menu_items:
        item["created_at"] = ts(14400)
        item["updated_at"] = ts(60)

    orders = [
        {
            "order_id": "BB-261223-A4K9P2",
            "user_id": "usr_ananya",
            "customer_name": "Ananya Sharma",
            "customer_email": "ananya@bytebite.app",
            "customer_phone": "+91 98450 11223",
            "restaurant_id": "rest_ember_crust",
            "restaurant_name": "Ember & Crust",
            "items": [
                {"item_id": "itm_ec_01", "name": "Margherita DOP", "price": 449, "quantity": 1, "is_veg": True},
                {"item_id": "itm_ec_04", "name": "Burrata & Pesto Flatbread", "price": 329, "quantity": 1, "is_veg": True},
            ],
            "subtotal": 778,
            "discount": 150,
            "delivery_fee": 35,
            "tax": 31.4,
            "tip": 30,
            "total": 724.4,
            "promo_code": "BYTE20",
            "payment_method": "UPI",
            "delivery_address": "42, 12th Main Road, HAL 2nd Stage, Indiranagar, Bengaluru 560038",
            "instructions": "Ring the doorbell once, leave on foyer bench if busy.",
            "status": "Out for Delivery",
            "status_history": [
                {"status": "Placed", "timestamp": ts(28), "note": "Order received by byte&bite Cloud"},
                {"status": "Confirmed", "timestamp": ts(25), "note": "Accepted by Ember & Crust kitchen"},
                {"status": "Preparing", "timestamp": ts(19), "note": "Sourdough stretching & wood-fired baking"},
                {"status": "Out for Delivery", "timestamp": ts(7), "note": "Picked up by Rohan Kulkarni"},
            ],
            "rider": DEFAULT_RIDERS[0],
            "eta_minutes": 9,
            "cancel_reason": "",
            "created_at": ts(28),
            "updated_at": ts(7),
        },
        {
            "order_id": "BB-261223-M7Q3X1",
            "user_id": "usr_ananya",
            "customer_name": "Ananya Sharma",
            "customer_email": "ananya@bytebite.app",
            "customer_phone": "+91 98450 11223",
            "restaurant_id": "rest_seoul_bowl",
            "restaurant_name": "Seoul Bowl Co.",
            "items": [
                {"item_id": "itm_sb_01", "name": "Crispy Gochujang Chicken Bowl", "price": 419, "quantity": 1, "is_veg": False},
                {"item_id": "itm_sb_05", "name": "Yuzu Ginger Cooler", "price": 159, "quantity": 1, "is_veg": True},
            ],
            "subtotal": 578,
            "discount": 0,
            "delivery_fee": 0,
            "tax": 28.9,
            "tip": 20,
            "total": 626.9,
            "promo_code": "FREEDEL",
            "payment_method": "Card",
            "delivery_address": "Tower B, 5th Floor, Embassy GolfLinks, Domlur, Bengaluru 560071",
            "instructions": "Extra chili oil sachet please.",
            "status": "Preparing",
            "status_history": [
                {"status": "Placed", "timestamp": ts(12), "note": "Order received by byte&bite Cloud"},
                {"status": "Confirmed", "timestamp": ts(10), "note": "Accepted by Seoul Bowl Co."},
                {"status": "Preparing", "timestamp": ts(6), "note": "Glazing gochujang chicken & plating rice bowl"},
            ],
            "rider": None,
            "eta_minutes": 18,
            "cancel_reason": "",
            "created_at": ts(12),
            "updated_at": ts(6),
        },
        {
            "order_id": "BB-261222-D8N5W4",
            "user_id": "usr_ananya",
            "customer_name": "Ananya Sharma",
            "customer_email": "ananya@bytebite.app",
            "customer_phone": "+91 98450 11223",
            "restaurant_id": "rest_spice_route",
            "restaurant_name": "Spice Route Kitchen",
            "items": [
                {"item_id": "itm_sr_01", "name": "Old Delhi Butter Chicken", "price": 469, "quantity": 1, "is_veg": False},
                {"item_id": "itm_sr_04", "name": "Garlic Butter Tandoori Naan", "price": 89, "quantity": 2, "is_veg": True},
            ],
            "subtotal": 647,
            "discount": 100,
            "delivery_fee": 29,
            "tax": 27.35,
            "tip": 40,
            "total": 643.35,
            "promo_code": "FIRSTBITE",
            "payment_method": "UPI",
            "delivery_address": "42, 12th Main Road, HAL 2nd Stage, Indiranagar, Bengaluru 560038",
            "instructions": "",
            "status": "Delivered",
            "status_history": [
                {"status": "Placed", "timestamp": ts(1480), "note": "Order received by byte&bite Cloud"},
                {"status": "Confirmed", "timestamp": ts(1477), "note": "Accepted by Spice Route Kitchen"},
                {"status": "Preparing", "timestamp": ts(1470), "note": "Clay oven active"},
                {"status": "Out for Delivery", "timestamp": ts(1456), "note": "Picked up by Meera Nair"},
                {"status": "Delivered", "timestamp": ts(1442), "note": "Delivered at doorstep"},
            ],
            "rider": DEFAULT_RIDERS[1],
            "eta_minutes": 0,
            "cancel_reason": "",
            "created_at": ts(1480),
            "updated_at": ts(1442),
        },
    ]

    reviews = [
        {
            "restaurant_id": "rest_ember_crust",
            "review_id": "rev_ec_01",
            "user_id": "usr_ananya",
            "user_name": "Ananya Sharma",
            "rating": 5,
            "comment": "Arrived piping hot with that blistered leopard crust intact. Burrata flatbread is a must!",
            "created_at": ts(900),
        },
        {
            "restaurant_id": "rest_ember_crust",
            "review_id": "rev_ec_02",
            "user_id": "usr_guest_01",
            "user_name": "Siddharth M.",
            "rating": 5,
            "comment": "Hands down the best sourdough Neapolitan pizza delivery in Indiranagar.",
            "created_at": ts(2100),
        },
        {
            "restaurant_id": "rest_spice_route",
            "review_id": "rev_sr_01",
            "user_id": "usr_ananya",
            "user_name": "Ananya Sharma",
            "rating": 5,
            "comment": "Creamy makhani balance without feeling heavy, and the garlic naan stayed super soft.",
            "created_at": ts(1400),
        },
        {
            "restaurant_id": "rest_seoul_bowl",
            "review_id": "rev_sb_01",
            "user_id": "usr_guest_02",
            "user_name": "Riya Patel",
            "rating": 5,
            "comment": "Gochujang chicken stayed crunchy even after a 20-minute delivery. The jammy egg was perfect.",
            "created_at": ts(1850),
        },
        {
            "restaurant_id": "rest_smash_co",
            "review_id": "rev_sm_01",
            "user_id": "usr_guest_03",
            "user_name": "Karan D.",
            "rating": 4,
            "comment": "Crispy seared edges and great pickles. Truffle fries travel surprisingly well.",
            "created_at": ts(3200),
        },
        {
            "restaurant_id": "rest_green_fork",
            "review_id": "rev_gf_01",
            "user_id": "usr_guest_04",
            "user_name": "Neha K.",
            "rating": 5,
            "comment": "Fresh ingredients, generous hummus scoop, and actually keeps me full after workouts.",
            "created_at": ts(2600),
        },
        {
            "restaurant_id": "rest_matcha_bakes",
            "review_id": "rev_mb_01",
            "user_id": "usr_ananya",
            "user_name": "Ananya Sharma",
            "rating": 5,
            "comment": "The flaky sea salt on top of the Belgian chocolate cake is pure magic.",
            "created_at": ts(640),
        },
    ]

    topic_preview = SNS_TOPIC_ARN or f"arn:aws:sns:{AWS_REGION}:000000000000:bytebite-order-events"
    notifications = [
        {
            "notification_id": "ntf_seed_01",
            "event_type": "ORDER_PLACED",
            "order_id": "BB-261223-A4K9P2",
            "recipient": "ananya@bytebite.app",
            "subject": "[byte&bite] Order Confirmed #BB-261223-A4K9P2",
            "message": "Your order at Ember & Crust (₹724.40) has been placed and routed to the kitchen.",
            "topic_arn": topic_preview,
            "sns_message_id": "sim-seed-0001-placed",
            "channel": "local_simulation",
            "status": "SIMULATED",
            "attributes": {"event_type": "ORDER_PLACED", "order_id": "BB-261223-A4K9P2", "restaurant": "Ember & Crust"},
            "created_at": ts(28),
        },
        {
            "notification_id": "ntf_seed_02",
            "event_type": "ORDER_OUT_FOR_DELIVERY",
            "order_id": "BB-261223-A4K9P2",
            "recipient": "ananya@bytebite.app",
            "subject": "[byte&bite] On the Way! Order #BB-261223-A4K9P2",
            "message": "Rohan Kulkarni picked up your Ember & Crust order on Ather 450X · KA-03-EV-4821. ETA: ~9 mins.",
            "topic_arn": topic_preview,
            "sns_message_id": "sim-seed-0002-dispatch",
            "channel": "local_simulation",
            "status": "SIMULATED",
            "attributes": {"event_type": "ORDER_OUT_FOR_DELIVERY", "order_id": "BB-261223-A4K9P2", "rider": "Rohan Kulkarni"},
            "created_at": ts(7),
        },
        {
            "notification_id": "ntf_seed_03",
            "event_type": "ORDER_PREPARING",
            "order_id": "BB-261223-M7Q3X1",
            "recipient": "ananya@bytebite.app",
            "subject": "[byte&bite] Kitchen is Preparing #BB-261223-M7Q3X1",
            "message": "Seoul Bowl Co. is freshly preparing your order. Estimated delivery in 18 minutes.",
            "topic_arn": topic_preview,
            "sns_message_id": "sim-seed-0003-prep",
            "channel": "local_simulation",
            "status": "SIMULATED",
            "attributes": {"event_type": "ORDER_PREPARING", "order_id": "BB-261223-M7Q3X1", "restaurant": "Seoul Bowl Co."},
            "created_at": ts(6),
        },
        {
            "notification_id": "ntf_seed_04",
            "event_type": "ORDER_DELIVERED",
            "order_id": "BB-261222-D8N5W4",
            "recipient": "ananya@bytebite.app",
            "subject": "[byte&bite] Delivered! Enjoy your Spice Route Kitchen meal",
            "message": "Order #BB-261222-D8N5W4 has been delivered by Meera Nair. Enjoy your meal & leave a rating!",
            "topic_arn": topic_preview,
            "sns_message_id": "sim-seed-0004-delivered",
            "channel": "local_simulation",
            "status": "SIMULATED",
            "attributes": {"event_type": "ORDER_DELIVERED", "order_id": "BB-261222-D8N5W4", "rider": "Meera Nair"},
            "created_at": ts(1442),
        },
    ]

    return {
        "meta": {
            "project": "byte&bite",
            "schema_version": 1,
            "seeded_at": utc_now_iso(),
        },
        "users": users,
        "restaurants": restaurants,
        "menu_items": menu_items,
        "orders": orders,
        "reviews": reviews,
        "notifications": notifications,
        "carts": {},
    }


# ---------------------------------------------------------------------------
# Dual-Mode Persistence Layer (Local JSON Demo Mode vs AWS DynamoDB)
# ---------------------------------------------------------------------------

class ByteBiteStore:
    """Unified repository supporting AWS DynamoDB and persistent local JSON."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.mode = "demo"
        self.status_reason = "Running in Local Demo Mode (persistent JSON storage)."
        self.ec2_instance_id: Optional[str] = None
        self.iam_identity_arn: Optional[str] = None
        self.dynamodb = None
        self.sns_client = None
        self.tables: Dict[str, Any] = {}
        self._data: Dict[str, Any] = {}

        self._init_backend()

    def _init_backend(self) -> None:
        if REQUESTED_MODE == "demo":
            self.mode = "demo"
            self.status_reason = "APP_MODE=demo — using persistent local JSON store (instance/demo_data.json)."
            self._load_local_data()
            return

        # Attempt AWS initialization using Boto3's default credential provider chain
        # (On EC2 this automatically uses the attached IAM Role / Instance Profile)
        boto_cfg = BotoConfig(
            region_name=AWS_REGION,
            connect_timeout=2,
            read_timeout=3,
            retries={"max_attempts": 1},
        )
        try:
            session_aws = boto3.Session(region_name=AWS_REGION)
            creds = session_aws.get_credentials()
            if creds is None:
                raise NoCredentialsError()

            ddb_client = session_aws.client("dynamodb", config=boto_cfg)
            # Probe primary restaurants table to confirm connectivity & IAM access
            ddb_client.describe_table(TableName=TABLE_NAMES["restaurants"])

            self.dynamodb = session_aws.resource("dynamodb", config=boto_cfg)
            self.tables = {k: self.dynamodb.Table(v) for k, v in TABLE_NAMES.items()}
            self.sns_client = session_aws.client("sns", config=boto_cfg)
            self.mode = "aws"
            self.status_reason = f"Connected to Amazon DynamoDB in {AWS_REGION} via Boto3 default credential chain."

            try:
                sts = session_aws.client("sts", config=boto_cfg)
                self.iam_identity_arn = sts.get_caller_identity().get("Arn")
            except (ClientError, BotoCoreError):
                self.iam_identity_arn = None

            self.ec2_instance_id = _detect_ec2_instance_id()
            logger.info("AWS mode active | region=%s | iam_arn=%s", AWS_REGION, self.iam_identity_arn or "unavailable")
        except (NoCredentialsError, ClientError, BotoCoreError, Exception) as exc:
            if REQUESTED_MODE == "aws":
                logger.error("APP_MODE=aws requested, but AWS initialization failed: %s", exc)
                self.mode = "demo"
                self.status_reason = (
                    f"AWS mode unavailable ({type(exc).__name__}); safely running Local Demo fallback. "
                    "Verify IAM role, DynamoDB tables, and AWS_REGION."
                )
            else:
                self.mode = "demo"
                self.status_reason = (
                    "Local Demo Mode active (AWS credentials or DynamoDB tables not detected). "
                    "All data persists in instance/demo_data.json."
                )
            logger.info("Using Local Demo Mode: %s", self.status_reason)
            self._load_local_data()

    # -- Local JSON helpers -------------------------------------------------

    def _load_local_data(self) -> None:
        with self._lock:
            if DEMO_DATA_PATH.exists():
                try:
                    raw = DEMO_DATA_PATH.read_text(encoding="utf-8")
                    loaded = json.loads(raw)
                    for key in ("users", "restaurants", "menu_items", "orders", "reviews", "notifications"):
                        loaded.setdefault(key, [])
                    loaded.setdefault("carts", {})
                    self._data = loaded
                    logger.info("Loaded persistent demo data from %s", DEMO_DATA_PATH)
                    return
                except (json.JSONDecodeError, OSError) as exc:
                    logger.warning("Failed reading %s (%s); regenerating seed data.", DEMO_DATA_PATH, exc)
            self._data = build_seed_data()
            self._save_local_data()
            logger.info("Initialized fresh demo data at %s", DEMO_DATA_PATH)

    def _save_local_data(self) -> None:
        with self._lock:
            INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".demo_data_", suffix=".tmp", dir=str(INSTANCE_DIR))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                    json.dump(self._data, tmp, indent=2, ensure_ascii=False)
                os.replace(tmp_path, DEMO_DATA_PATH)
            except Exception:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise

    def _ddb_scan_all(self, table_key: str) -> List[Dict[str, Any]]:
        table = self.tables[table_key]
        items: List[Dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return _from_ddb(items)

    # -- Users --------------------------------------------------------------

    def list_users(self) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            return self._ddb_scan_all("users")
        with self._lock:
            return copy.deepcopy(self._data["users"])

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        if not user_id:
            return None
        if self.mode == "aws":
            resp = self.tables["users"].get_item(Key={"user_id": user_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else None
        with self._lock:
            for u in self._data["users"]:
                if u["user_id"] == user_id:
                    return copy.deepcopy(u)
            return None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        target = email.strip().lower()
        if self.mode == "aws":
            try:
                resp = self.tables["users"].query(
                    IndexName="email-index",
                    KeyConditionExpression=Key("email").eq(target),
                )
                items = resp.get("Items", [])
                return _from_ddb(items[0]) if items else None
            except ClientError:
                for u in self._ddb_scan_all("users"):
                    if u.get("email", "").lower() == target:
                        return u
                return None
        with self._lock:
            for u in self._data["users"]:
                if u["email"].lower() == target:
                    return copy.deepcopy(u)
            return None

    def save_user(self, user: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["users"].put_item(Item=_to_ddb(user))
            return user
        with self._lock:
            for idx, existing in enumerate(self._data["users"]):
                if existing["user_id"] == user["user_id"]:
                    self._data["users"][idx] = copy.deepcopy(user)
                    self._save_local_data()
                    return copy.deepcopy(user)
            self._data["users"].append(copy.deepcopy(user))
            self._save_local_data()
            return copy.deepcopy(user)

    # -- Restaurants --------------------------------------------------------

    def list_restaurants(self) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            items = self._ddb_scan_all("restaurants")
        else:
            with self._lock:
                items = copy.deepcopy(self._data["restaurants"])
        items.sort(key=lambda r: (not r.get("featured", False), -_safe_float(r.get("rating", 0)), r.get("name", "")))
        return items

    def get_restaurant(self, restaurant_id: str) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["restaurants"].get_item(Key={"restaurant_id": restaurant_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else None
        with self._lock:
            for r in self._data["restaurants"]:
                if r["restaurant_id"] == restaurant_id:
                    return copy.deepcopy(r)
            return None

    def save_restaurant(self, rest: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["restaurants"].put_item(Item=_to_ddb(rest))
            return rest
        with self._lock:
            for idx, existing in enumerate(self._data["restaurants"]):
                if existing["restaurant_id"] == rest["restaurant_id"]:
                    self._data["restaurants"][idx] = copy.deepcopy(rest)
                    self._save_local_data()
                    return copy.deepcopy(rest)
            self._data["restaurants"].append(copy.deepcopy(rest))
            self._save_local_data()
            return copy.deepcopy(rest)

    def delete_restaurant(self, restaurant_id: str) -> bool:
        if self.mode == "aws":
            existing = self.get_restaurant(restaurant_id)
            if not existing:
                return False
            self.tables["restaurants"].delete_item(Key={"restaurant_id": restaurant_id})
            for item in self.list_menu_items(restaurant_id):
                self.tables["menu_items"].delete_item(
                    Key={"restaurant_id": restaurant_id, "item_id": item["item_id"]}
                )
            return True
        with self._lock:
            before = len(self._data["restaurants"])
            self._data["restaurants"] = [r for r in self._data["restaurants"] if r["restaurant_id"] != restaurant_id]
            if len(self._data["restaurants"]) == before:
                return False
            self._data["menu_items"] = [m for m in self._data["menu_items"] if m["restaurant_id"] != restaurant_id]
            self._save_local_data()
            return True

    # -- Menu Items ---------------------------------------------------------

    def list_menu_items(self, restaurant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            if restaurant_id:
                resp = self.tables["menu_items"].query(
                    KeyConditionExpression=Key("restaurant_id").eq(restaurant_id)
                )
                items = _from_ddb(resp.get("Items", []))
            else:
                items = self._ddb_scan_all("menu_items")
        else:
            with self._lock:
                items = [
                    copy.deepcopy(m)
                    for m in self._data["menu_items"]
                    if not restaurant_id or m["restaurant_id"] == restaurant_id
                ]
        items.sort(key=lambda m: (m.get("category", ""), not m.get("is_bestseller", False), m.get("name", "")))
        return items

    def get_menu_item(self, item_id: str, restaurant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            if restaurant_id:
                resp = self.tables["menu_items"].get_item(
                    Key={"restaurant_id": restaurant_id, "item_id": item_id}
                )
                item = resp.get("Item")
                return _from_ddb(item) if item else None
            for m in self._ddb_scan_all("menu_items"):
                if m.get("item_id") == item_id:
                    return m
            return None
        with self._lock:
            for m in self._data["menu_items"]:
                if m["item_id"] == item_id and (not restaurant_id or m["restaurant_id"] == restaurant_id):
                    return copy.deepcopy(m)
            return None

    def save_menu_item(self, item: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["menu_items"].put_item(Item=_to_ddb(item))
            return item
        with self._lock:
            for idx, existing in enumerate(self._data["menu_items"]):
                if existing["item_id"] == item["item_id"]:
                    self._data["menu_items"][idx] = copy.deepcopy(item)
                    self._save_local_data()
                    return copy.deepcopy(item)
            self._data["menu_items"].append(copy.deepcopy(item))
            self._save_local_data()
            return copy.deepcopy(item)

    def delete_menu_item(self, item_id: str, restaurant_id: Optional[str] = None) -> bool:
        existing = self.get_menu_item(item_id, restaurant_id=restaurant_id)
        if not existing:
            return False
        if self.mode == "aws":
            self.tables["menu_items"].delete_item(
                Key={"restaurant_id": existing["restaurant_id"], "item_id": item_id}
            )
            return True
        with self._lock:
            self._data["menu_items"] = [m for m in self._data["menu_items"] if m["item_id"] != item_id]
            self._save_local_data()
            return True

    # -- Carts --------------------------------------------------------------

    def get_cart(self, cart_id: str) -> Dict[str, Any]:
        empty = {"cart_id": cart_id, "restaurant_id": "", "restaurant_name": "", "items": [], "promo_code": ""}
        if self.mode == "aws":
            resp = self.tables["carts"].get_item(Key={"cart_id": cart_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else empty
        with self._lock:
            stored = self._data["carts"].get(cart_id)
            return copy.deepcopy(stored) if stored else empty

    def save_cart(self, cart: Dict[str, Any]) -> Dict[str, Any]:
        cart["updated_at"] = utc_now_iso()
        if self.mode == "aws":
            self.tables["carts"].put_item(Item=_to_ddb(cart))
            return cart
        with self._lock:
            self._data["carts"][cart["cart_id"]] = copy.deepcopy(cart)
            self._save_local_data()
            return copy.deepcopy(cart)

    def clear_cart(self, cart_id: str) -> None:
        if self.mode == "aws":
            self.tables["carts"].delete_item(Key={"cart_id": cart_id})
            return
        with self._lock:
            self._data["carts"].pop(cart_id, None)
            self._save_local_data()

    # -- Orders -------------------------------------------------------------

    def list_orders(self, user_id: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            if user_id:
                try:
                    resp = self.tables["orders"].query(
                        IndexName="user_id-index",
                        KeyConditionExpression=Key("user_id").eq(user_id),
                    )
                    orders = _from_ddb(resp.get("Items", []))
                except ClientError:
                    orders = [o for o in self._ddb_scan_all("orders") if o.get("user_id") == user_id]
            else:
                orders = self._ddb_scan_all("orders")
        else:
            with self._lock:
                orders = [
                    copy.deepcopy(o)
                    for o in self._data["orders"]
                    if not user_id or o.get("user_id") == user_id
                ]
        if status and status.lower() != "all":
            orders = [o for o in orders if o.get("status", "").lower() == status.lower()]
        orders.sort(key=lambda o: o.get("created_at", ""), reverse=True)
        return orders

    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["orders"].get_item(Key={"order_id": order_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else None
        with self._lock:
            for o in self._data["orders"]:
                if o["order_id"] == order_id:
                    return copy.deepcopy(o)
            return None

    def save_order(self, order: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["orders"].put_item(Item=_to_ddb(order))
            return order
        with self._lock:
            for idx, existing in enumerate(self._data["orders"]):
                if existing["order_id"] == order["order_id"]:
                    self._data["orders"][idx] = copy.deepcopy(order)
                    self._save_local_data()
                    return copy.deepcopy(order)
            self._data["orders"].insert(0, copy.deepcopy(order))
            self._save_local_data()
            return copy.deepcopy(order)

    # -- Reviews ------------------------------------------------------------

    def list_reviews(self, restaurant_id: str) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["reviews"].query(
                KeyConditionExpression=Key("restaurant_id").eq(restaurant_id)
            )
            reviews = _from_ddb(resp.get("Items", []))
        else:
            with self._lock:
                reviews = [copy.deepcopy(r) for r in self._data["reviews"] if r["restaurant_id"] == restaurant_id]
        reviews.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return reviews

    def save_review(self, review: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["reviews"].put_item(Item=_to_ddb(review))
            return review
        with self._lock:
            self._data["reviews"].insert(0, copy.deepcopy(review))
            self._save_local_data()
            return copy.deepcopy(review)

    # -- Notifications (SNS log) --------------------------------------------

    def list_notifications(self, order_id: Optional[str] = None, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            items = self._ddb_scan_all("notifications")
        else:
            with self._lock:
                items = copy.deepcopy(self._data["notifications"])
        if order_id:
            items = [n for n in items if n.get("order_id") == order_id]
        if event_type and event_type.lower() != "all":
            items = [n for n in items if n.get("event_type", "").upper() == event_type.upper()]
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def save_notification(self, notification: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["notifications"].put_item(Item=_to_ddb(notification))
            return notification
        with self._lock:
            self._data["notifications"].insert(0, copy.deepcopy(notification))
            # Keep last 200 simulated notifications locally
            self._data["notifications"] = self._data["notifications"][:200]
            self._save_local_data()
            return copy.deepcopy(notification)

    def delete_notification(self, notification_id: str) -> bool:
        if self.mode == "aws":
            resp = self.tables["notifications"].get_item(Key={"notification_id": notification_id})
            if not resp.get("Item"):
                return False
            self.tables["notifications"].delete_item(Key={"notification_id": notification_id})
            return True
        with self._lock:
            before = len(self._data["notifications"])
            self._data["notifications"] = [
                n for n in self._data["notifications"] if n["notification_id"] != notification_id
            ]
            if len(self._data["notifications"]) == before:
                return False
            self._save_local_data()
            return True

    # -- SNS Publishing -----------------------------------------------------

    def publish_sns(
        self,
        event_type: str,
        subject: str,
        message: str,
        recipient: str = "all-subscribers@bytebite.app",
        order_id: str = "",
        attributes: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Publish to Amazon SNS in AWS mode, or simulate locally in Demo Mode."""
        attrs = dict(attributes or {})
        attrs["event_type"] = event_type
        if order_id:
            attrs["order_id"] = order_id

        topic_arn = SNS_TOPIC_ARN or f"arn:aws:sns:{AWS_REGION}:000000000000:bytebite-order-events"
        channel = "local_simulation"
        status = "SIMULATED"
        sns_message_id = f"sim-{uuid.uuid4().hex[:12]}"
        error_detail = ""

        if self.mode == "aws" and self.sns_client and SNS_TOPIC_ARN:
            msg_attrs = {
                str(k): {"DataType": "String", "StringValue": str(v)}
                for k, v in attrs.items()
                if v is not None and str(v) != ""
            }
            try:
                resp = self.sns_client.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes=msg_attrs,
                )
                channel = "aws_sns"
                status = "DELIVERED"
                sns_message_id = resp.get("MessageId", "")
                logger.info("SNS PUBLISHED | event=%s | order=%s | message_id=%s", event_type, order_id, sns_message_id)
            except (ClientError, BotoCoreError) as exc:
                channel = "aws_sns"
                status = "FAILED"
                sns_message_id = ""
                error_detail = str(exc)
                logger.error("SNS PUBLISH FAILED | event=%s | order=%s | err=%s", event_type, order_id, exc)
        else:
            logger.info(
                "SNS SIMULATED | event=%s | order=%s | subject=%s | recipient=%s",
                event_type,
                order_id,
                subject,
                recipient,
            )

        record = {
            "notification_id": f"ntf_{uuid.uuid4().hex[:10]}",
            "event_type": event_type,
            "order_id": order_id,
            "recipient": recipient,
            "subject": subject,
            "message": message,
            "topic_arn": topic_arn,
            "sns_message_id": sns_message_id,
            "channel": channel,
            "status": status,
            "error": error_detail,
            "attributes": attrs,
            "created_at": utc_now_iso(),
        }
        return self.save_notification(record)


# ---------------------------------------------------------------------------
# Flask App Initialization
# ---------------------------------------------------------------------------

app = Flask(__name__)
app.config["SECRET_KEY"] = _load_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["JSON_SORT_KEYS"] = False

store = ByteBiteStore()


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def _get_cart_id() -> str:
    cid = session.get("cart_id")
    if not cid:
        cid = f"cart_{uuid.uuid4().hex[:12]}"
        session["cart_id"] = cid
    return cid


def _get_current_user() -> Optional[Dict[str, Any]]:
    uid = session.get("user_id")
    if not uid:
        return None
    user = store.get_user_by_id(uid)
    if not user:
        session.pop("user_id", None)
        return None
    return user


def _build_cart_payload(cart_id: Optional[str] = None) -> Dict[str, Any]:
    cid = cart_id or _get_cart_id()
    cart = store.get_cart(cid)
    delivery_fee_base = 0.0
    if cart.get("restaurant_id"):
        rest = store.get_restaurant(cart["restaurant_id"])
        delivery_fee_base = _safe_float(rest.get("delivery_fee", 30)) if rest else 30.0
    bill = _calc_bill(cart.get("items", []), delivery_fee_base, cart.get("promo_code"))
    return {
        "cart_id": cid,
        "restaurant_id": cart.get("restaurant_id", ""),
        "restaurant_name": cart.get("restaurant_name", ""),
        "items": cart.get("items", []),
        "item_count": sum(_safe_int(i.get("quantity", 1)) for i in cart.get("items", [])),
        "promo_code": bill["promo_code"],
        "promo_label": bill["promo_label"],
        "promo_error": bill["promo_error"],
        "subtotal": bill["subtotal"],
        "discount": bill["discount"],
        "delivery_fee": bill["delivery_fee"],
        "tax": bill["tax"],
        "total": bill["total"],
    }


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _get_current_user():
            return jsonify({"error": "Authentication required. Please sign in."}), 401
        return fn(*args, **kwargs)
    return wrapper


def require_partner(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = _get_current_user()
        if not user:
            return jsonify({"error": "Please sign in as a Partner or Admin to perform this action."}), 401
        if user.get("role") not in {"partner", "admin"}:
            return jsonify({"error": "Partner or Admin role required for this action."}), 403
        return fn(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_globals():
    user = _get_current_user()
    cart_summary = _build_cart_payload()
    return {
        "current_user": _sanitize_user(user) if user else None,
        "cart_count": cart_summary["item_count"],
        "app_mode": store.mode,
        "aws_region": AWS_REGION,
        "promo_codes": list(PROMO_CODES.values()),
    }


# ---------------------------------------------------------------------------
# HTML Page Routes
# ---------------------------------------------------------------------------

@app.route("/")
def page_index():
    restaurants = store.list_restaurants()
    all_menu = store.list_menu_items()
    rest_map = {r["restaurant_id"]: r for r in restaurants}
    bestsellers = []
    for item in all_menu:
        if item.get("is_bestseller") and item.get("is_available", True):
            r = rest_map.get(item["restaurant_id"])
            if r:
                bestsellers.append({**item, "restaurant_name": r["name"], "delivery_time_min": r["delivery_time_min"]})
    cuisines = sorted({r["cuisine"] for r in restaurants})
    return render_template(
        "index.html",
        restaurants=restaurants,
        bestsellers=bestsellers[:8],
        cuisines=cuisines,
        active_page="home",
    )


@app.route("/restaurants")
def page_restaurants():
    restaurants = store.list_restaurants()
    cuisines = sorted({r["cuisine"] for r in restaurants})
    return render_template(
        "restaurants.html",
        restaurants=restaurants,
        cuisines=cuisines,
        active_page="restaurants",
    )


@app.route("/restaurant/<restaurant_id>")
def page_restaurant_detail(restaurant_id: str):
    restaurant = store.get_restaurant(restaurant_id)
    if not restaurant:
        abort(404)
    menu = store.list_menu_items(restaurant_id)
    categories: Dict[str, List[Dict[str, Any]]] = {}
    for item in menu:
        categories.setdefault(item.get("category", "Menu"), []).append(item)
    reviews = store.list_reviews(restaurant_id)
    return render_template(
        "restaurant.html",
        restaurant=restaurant,
        categories=categories,
        menu_count=len(menu),
        reviews=reviews,
        active_page="restaurants",
    )


@app.route("/cart")
def page_cart():
    return render_template(
        "cart.html",
        cart=_build_cart_payload(),
        active_page="cart",
    )


@app.route("/orders")
def page_orders():
    user = _get_current_user()
    if user and user.get("role") in {"partner", "admin"}:
        orders = store.list_orders()
    elif user:
        orders = store.list_orders(user_id=user["user_id"])
    else:
        # Guest demo view shows seeded sample orders so visitors can inspect tracking right away
        orders = store.list_orders(user_id=session.get("guest_order_owner", "usr_ananya"))
    return render_template("orders.html", orders=orders, active_page="orders")


@app.route("/orders/<order_id>")
def page_order_detail(order_id: str):
    order = store.get_order(order_id)
    if not order:
        abort(404)
    notifications = store.list_notifications(order_id=order_id)
    return render_template(
        "order_detail.html",
        order=order,
        order_statuses=ORDER_STATUSES,
        notifications=notifications,
        riders=DEFAULT_RIDERS,
        active_page="orders",
    )


@app.route("/partner")
def page_partner():
    restaurants = store.list_restaurants()
    menu_items = store.list_menu_items()
    orders = store.list_orders()
    notifications = store.list_notifications()
    rest_map = {r["restaurant_id"]: r["name"] for r in restaurants}
    metrics = _compute_metrics(restaurants, orders, notifications)
    return render_template(
        "partner.html",
        restaurants=restaurants,
        menu_items=menu_items,
        rest_map=rest_map,
        orders=orders,
        notifications=notifications[:20],
        metrics=metrics,
        order_statuses=ORDER_STATUSES,
        table_names=TABLE_NAMES,
        sns_topic_arn=SNS_TOPIC_ARN,
        riders=DEFAULT_RIDERS,
        active_page="partner",
    )


@app.route("/notifications")
def page_notifications():
    notifications = store.list_notifications()
    health = _build_health_payload()
    return render_template(
        "notifications.html",
        notifications=notifications,
        health=health,
        active_page="notifications",
    )


# ---------------------------------------------------------------------------
# REST API — Health & Metrics
# ---------------------------------------------------------------------------

def _compute_metrics(
    restaurants: Optional[List[Dict[str, Any]]] = None,
    orders: Optional[List[Dict[str, Any]]] = None,
    notifications: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    restaurants = restaurants if restaurants is not None else store.list_restaurants()
    orders = orders if orders is not None else store.list_orders()
    notifications = notifications if notifications is not None else store.list_notifications()

    active_orders = [o for o in orders if o.get("status") not in {"Delivered", "Cancelled"}]
    delivered = [o for o in orders if o.get("status") == "Delivered"]
    revenue = round(sum(_safe_float(o.get("total")) for o in orders if o.get("status") != "Cancelled"), 2)
    avg_order = round(revenue / max(1, len([o for o in orders if o.get("status") != "Cancelled"])), 2)
    return {
        "total_restaurants": len(restaurants),
        "open_restaurants": sum(1 for r in restaurants if r.get("is_open", True)),
        "total_orders": len(orders),
        "active_orders": len(active_orders),
        "delivered_orders": len(delivered),
        "total_revenue": revenue,
        "avg_order_value": avg_order,
        "total_notifications": len(notifications),
    }


def _build_health_payload() -> Dict[str, Any]:
    return {
        "status": "ok",
        "project": "byte&bite",
        "mode": store.mode,
        "requested_mode": REQUESTED_MODE,
        "status_reason": store.status_reason,
        "aws_region": AWS_REGION,
        "dynamodb_tables": TABLE_NAMES,
        "sns_configured": bool(store.mode == "aws" and SNS_TOPIC_ARN),
        "sns_topic_arn": SNS_TOPIC_ARN or f"arn:aws:sns:{AWS_REGION}:000000000000:bytebite-order-events (simulated)",
        "iam_identity_arn": store.iam_identity_arn,
        "ec2_instance_id": store.ec2_instance_id,
        "local_store_path": "instance/demo_data.json" if store.mode == "demo" else None,
        "timestamp": utc_now_iso(),
    }


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify(_build_health_payload())


@app.route("/api/metrics", methods=["GET"])
def api_metrics():
    return jsonify(_compute_metrics())


# ---------------------------------------------------------------------------
# REST API — Authentication & Profile
# ---------------------------------------------------------------------------

@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    user = _get_current_user()
    if not user:
        return jsonify({"authenticated": False, "user": None})
    return jsonify({"authenticated": True, "user": _sanitize_user(user)})


@app.route("/api/auth/register", methods=["POST"])
def api_auth_register():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    phone = str(data.get("phone", "")).strip()
    password = str(data.get("password", ""))
    role = str(data.get("role", "customer")).strip().lower()
    address_line = str(data.get("address", "")).strip()

    if len(name) < 2:
        return jsonify({"error": "Please enter your full name (at least 2 characters)."}), 400
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400
    if role not in {"customer", "partner"}:
        role = "customer"

    if store.get_user_by_email(email):
        return jsonify({"error": "An account with this email already exists."}), 409

    addresses = []
    if address_line:
        addresses.append({
            "id": f"addr_{uuid.uuid4().hex[:6]}",
            "label": "Home",
            "line": address_line,
            "city": "Bengaluru",
            "pincode": "560038",
        })

    new_user = {
        "user_id": f"usr_{uuid.uuid4().hex[:8]}",
        "email": email,
        "name": name,
        "phone": phone,
        "role": role,
        "password_hash": generate_password_hash(password),
        "addresses": addresses,
        "created_at": utc_now_iso(),
    }
    store.save_user(new_user)
    session["user_id"] = new_user["user_id"]
    session["guest_order_owner"] = new_user["user_id"]
    return jsonify({"user": _sanitize_user(new_user), "message": "Account created successfully!"}), 201


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = store.get_user_by_email(email)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_id"] = user["user_id"]
    session["guest_order_owner"] = user["user_id"]
    return jsonify({"user": _sanitize_user(user), "message": f"Welcome back, {user['name']}!"})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.pop("user_id", None)
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/profile", methods=["PUT"])
@require_auth
def api_auth_profile():
    user = _get_current_user()
    data = request.get_json(silent=True) or {}
    if "name" in data and len(str(data["name"]).strip()) >= 2:
        user["name"] = str(data["name"]).strip()
    if "phone" in data:
        user["phone"] = str(data["phone"]).strip()
    if "new_address" in data and isinstance(data["new_address"], dict):
        line = str(data["new_address"].get("line", "")).strip()
        if line:
            user.setdefault("addresses", []).append({
                "id": f"addr_{uuid.uuid4().hex[:6]}",
                "label": str(data["new_address"].get("label", "Saved")).strip() or "Saved",
                "line": line,
                "city": str(data["new_address"].get("city", "Bengaluru")).strip() or "Bengaluru",
                "pincode": str(data["new_address"].get("pincode", "")).strip(),
            })
    store.save_user(user)
    return jsonify({"user": _sanitize_user(user), "message": "Profile updated."})


# ---------------------------------------------------------------------------
# REST API — Restaurants (Full CRUD)
# ---------------------------------------------------------------------------

@app.route("/api/restaurants", methods=["GET"])
def api_list_restaurants():
    q = request.args.get("q", "").strip().lower()
    cuisine = request.args.get("cuisine", "").strip().lower()
    veg_only = request.args.get("veg", "").lower() == "true"
    open_only = request.args.get("open", "").lower() == "true"
    sort_by = request.args.get("sort", "featured").lower()

    restaurants = store.list_restaurants()
    if cuisine and cuisine != "all":
        restaurants = [r for r in restaurants if r.get("cuisine", "").lower() == cuisine]
    if veg_only:
        restaurants = [r for r in restaurants if r.get("is_veg_friendly", False)]
    if open_only:
        restaurants = [r for r in restaurants if r.get("is_open", True)]
    if q:
        matching_rest_ids = {
            m["restaurant_id"]
            for m in store.list_menu_items()
            if q in m.get("name", "").lower() or q in m.get("description", "").lower() or q in m.get("category", "").lower()
        }
        restaurants = [
            r for r in restaurants
            if q in r.get("name", "").lower()
            or q in r.get("cuisine", "").lower()
            or q in r.get("tagline", "").lower()
            or any(q in t.lower() for t in r.get("tags", []))
            or r["restaurant_id"] in matching_rest_ids
        ]

    if sort_by == "rating":
        restaurants.sort(key=lambda r: -_safe_float(r.get("rating")))
    elif sort_by == "time":
        restaurants.sort(key=lambda r: _safe_int(r.get("delivery_time_min"), 99))
    elif sort_by == "fee":
        restaurants.sort(key=lambda r: _safe_float(r.get("delivery_fee"), 99))

    return jsonify({"restaurants": restaurants, "count": len(restaurants)})


@app.route("/api/restaurants/<restaurant_id>", methods=["GET"])
def api_get_restaurant(restaurant_id: str):
    rest = store.get_restaurant(restaurant_id)
    if not rest:
        return jsonify({"error": "Restaurant not found."}), 404
    menu = store.list_menu_items(restaurant_id)
    reviews = store.list_reviews(restaurant_id)
    return jsonify({"restaurant": rest, "menu": menu, "reviews": reviews})


@app.route("/api/restaurants", methods=["POST"])
@require_partner
def api_create_restaurant():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    cuisine = str(data.get("cuisine", "")).strip()
    if len(name) < 2 or not cuisine:
        return jsonify({"error": "Restaurant name and cuisine are required."}), 400

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "kitchen"
    rest_id = f"rest_{slug[:16]}_{uuid.uuid4().hex[:4]}"
    user = _get_current_user()
    now_iso = utc_now_iso()

    allowed_images = [
        "/static/images/rest_ember_crust.jpg",
        "/static/images/rest_spice_route.jpg",
        "/static/images/rest_seoul_bowl.jpg",
        "/static/images/rest_smash_co.jpg",
        "/static/images/rest_green_fork.jpg",
        "/static/images/rest_matcha_bakes.jpg",
    ]
    image_url = str(data.get("image_url", "")).strip() or allowed_images[0]
    tags_raw = data.get("tags", [])
    if isinstance(tags_raw, str):
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
    else:
        tags = [str(t).strip() for t in tags_raw if str(t).strip()]

    rest = {
        "restaurant_id": rest_id,
        "name": name,
        "slug": slug,
        "cuisine": cuisine,
        "tagline": str(data.get("tagline", "")).strip() or f"Freshly prepared {cuisine} delivered fast.",
        "description": str(data.get("description", "")).strip() or f"Partner kitchen specializing in {cuisine}.",
        "address": str(data.get("address", "")).strip() or "Indiranagar, Bengaluru",
        "city": str(data.get("city", "Bengaluru")).strip() or "Bengaluru",
        "rating": 4.5,
        "review_count": 0,
        "delivery_time_min": max(10, _safe_int(data.get("delivery_time_min"), 25)),
        "delivery_fee": max(0.0, _safe_float(data.get("delivery_fee"), 29)),
        "min_order": max(0.0, _safe_float(data.get("min_order"), 199)),
        "price_tier": str(data.get("price_tier", "₹₹")).strip() or "₹₹",
        "is_open": bool(data.get("is_open", True)),
        "is_veg_friendly": bool(data.get("is_veg_friendly", True)),
        "featured": bool(data.get("featured", False)),
        "image_url": image_url,
        "tags": tags or [cuisine],
        "owner_id": user["user_id"],
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    store.save_restaurant(rest)
    return jsonify({"restaurant": rest, "message": f"Restaurant '{name}' created."}), 201


@app.route("/api/restaurants/<restaurant_id>", methods=["PUT"])
@require_partner
def api_update_restaurant(restaurant_id: str):
    rest = store.get_restaurant(restaurant_id)
    if not rest:
        return jsonify({"error": "Restaurant not found."}), 404
    data = request.get_json(silent=True) or {}

    for field in ("name", "cuisine", "tagline", "description", "address", "city", "price_tier", "image_url"):
        if field in data and str(data[field]).strip():
            rest[field] = str(data[field]).strip()
    if "delivery_time_min" in data:
        rest["delivery_time_min"] = max(10, _safe_int(data["delivery_time_min"], rest["delivery_time_min"]))
    if "delivery_fee" in data:
        rest["delivery_fee"] = max(0.0, _safe_float(data["delivery_fee"], rest["delivery_fee"]))
    if "min_order" in data:
        rest["min_order"] = max(0.0, _safe_float(data["min_order"], rest["min_order"]))
    for bfield in ("is_open", "is_veg_friendly", "featured"):
        if bfield in data:
            rest[bfield] = bool(data[bfield])
    if "tags" in data:
        raw = data["tags"]
        rest["tags"] = [t.strip() for t in raw.split(",") if t.strip()] if isinstance(raw, str) else list(raw)

    rest["updated_at"] = utc_now_iso()
    store.save_restaurant(rest)
    return jsonify({"restaurant": rest, "message": f"Updated '{rest['name']}'."})


@app.route("/api/restaurants/<restaurant_id>", methods=["DELETE"])
@require_partner
def api_delete_restaurant(restaurant_id: str):
    ok = store.delete_restaurant(restaurant_id)
    if not ok:
        return jsonify({"error": "Restaurant not found."}), 404
    return jsonify({"message": "Restaurant and its menu items deleted."})


# ---------------------------------------------------------------------------
# REST API — Menu Items (Full CRUD)
# ---------------------------------------------------------------------------

@app.route("/api/menu", methods=["GET"])
def api_list_menu():
    restaurant_id = request.args.get("restaurant_id", "").strip() or None
    q = request.args.get("q", "").strip().lower()
    veg_only = request.args.get("veg", "").lower() == "true"

    items = store.list_menu_items(restaurant_id)
    if veg_only:
        items = [m for m in items if m.get("is_veg")]
    if q:
        items = [
            m for m in items
            if q in m.get("name", "").lower()
            or q in m.get("description", "").lower()
            or q in m.get("category", "").lower()
        ]
    return jsonify({"items": items, "count": len(items)})


@app.route("/api/restaurants/<restaurant_id>/menu", methods=["GET"])
def api_restaurant_menu(restaurant_id: str):
    if not store.get_restaurant(restaurant_id):
        return jsonify({"error": "Restaurant not found."}), 404
    return jsonify({"items": store.list_menu_items(restaurant_id)})


@app.route("/api/menu", methods=["POST"])
@require_partner
def api_create_menu_item():
    data = request.get_json(silent=True) or {}
    restaurant_id = str(data.get("restaurant_id", "")).strip()
    name = str(data.get("name", "")).strip()
    price = _safe_float(data.get("price"), -1)

    rest = store.get_restaurant(restaurant_id)
    if not rest:
        return jsonify({"error": "Valid restaurant_id is required."}), 400
    if len(name) < 2:
        return jsonify({"error": "Dish name must be at least 2 characters."}), 400
    if price <= 0:
        return jsonify({"error": "Price must be greater than zero."}), 400

    now_iso = utc_now_iso()
    item = {
        "restaurant_id": restaurant_id,
        "item_id": f"itm_{uuid.uuid4().hex[:8]}",
        "name": name,
        "category": str(data.get("category", "Signatures")).strip() or "Signatures",
        "description": str(data.get("description", "")).strip() or "Freshly crafted by our kitchen team.",
        "price": price,
        "original_price": max(0.0, _safe_float(data.get("original_price"), 0)),
        "is_veg": bool(data.get("is_veg", True)),
        "is_spicy": bool(data.get("is_spicy", False)),
        "is_bestseller": bool(data.get("is_bestseller", False)),
        "is_available": bool(data.get("is_available", True)),
        "calories": max(0, _safe_int(data.get("calories"), 350)),
        "prep_time_min": max(3, _safe_int(data.get("prep_time_min"), 12)),
        "image_url": str(data.get("image_url", "")).strip() or rest.get("image_url", "/static/images/hero_feast.jpg"),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    store.save_menu_item(item)
    return jsonify({"item": item, "message": f"Added '{name}' to {rest['name']}."}), 201


@app.route("/api/menu/<item_id>", methods=["PUT"])
@require_partner
def api_update_menu_item(item_id: str):
    data = request.get_json(silent=True) or {}
    item = store.get_menu_item(item_id, restaurant_id=data.get("restaurant_id"))
    if not item:
        return jsonify({"error": "Menu item not found."}), 404

    for field in ("name", "category", "description", "image_url"):
        if field in data and str(data[field]).strip():
            item[field] = str(data[field]).strip()
    if "price" in data:
        new_price = _safe_float(data["price"], -1)
        if new_price <= 0:
            return jsonify({"error": "Price must be greater than zero."}), 400
        item["price"] = new_price
    if "original_price" in data:
        item["original_price"] = max(0.0, _safe_float(data["original_price"], 0))
    if "calories" in data:
        item["calories"] = max(0, _safe_int(data["calories"], item.get("calories", 0)))
    if "prep_time_min" in data:
        item["prep_time_min"] = max(3, _safe_int(data["prep_time_min"], item.get("prep_time_min", 12)))
    for bfield in ("is_veg", "is_spicy", "is_bestseller", "is_available"):
        if bfield in data:
            item[bfield] = bool(data[bfield])

    item["updated_at"] = utc_now_iso()
    store.save_menu_item(item)
    return jsonify({"item": item, "message": f"Updated '{item['name']}'."})


@app.route("/api/menu/<item_id>", methods=["DELETE"])
@require_partner
def api_delete_menu_item(item_id: str):
    restaurant_id = request.args.get("restaurant_id", "").strip() or None
    if not store.delete_menu_item(item_id, restaurant_id=restaurant_id):
        return jsonify({"error": "Menu item not found."}), 404
    return jsonify({"message": "Menu item deleted."})


# ---------------------------------------------------------------------------
# REST API — Reviews
# ---------------------------------------------------------------------------

@app.route("/api/restaurants/<restaurant_id>/reviews", methods=["GET"])
def api_list_reviews(restaurant_id: str):
    if not store.get_restaurant(restaurant_id):
        return jsonify({"error": "Restaurant not found."}), 404
    return jsonify({"reviews": store.list_reviews(restaurant_id)})


@app.route("/api/restaurants/<restaurant_id>/reviews", methods=["POST"])
def api_create_review(restaurant_id: str):
    rest = store.get_restaurant(restaurant_id)
    if not rest:
        return jsonify({"error": "Restaurant not found."}), 404

    data = request.get_json(silent=True) or {}
    rating = _safe_int(data.get("rating"), 0)
    comment = str(data.get("comment", "")).strip()
    if rating < 1 or rating > 5:
        return jsonify({"error": "Rating must be between 1 and 5 stars."}), 400
    if len(comment) < 4:
        return jsonify({"error": "Please write a short review (at least 4 characters)."}), 400

    user = _get_current_user()
    reviewer_name = user["name"] if user else (str(data.get("user_name", "")).strip() or "Food Explorer")

    review = {
        "restaurant_id": restaurant_id,
        "review_id": f"rev_{uuid.uuid4().hex[:8]}",
        "user_id": user["user_id"] if user else "guest",
        "user_name": reviewer_name,
        "rating": rating,
        "comment": comment,
        "created_at": utc_now_iso(),
    }
    store.save_review(review)

    # Recalculate rolling rating
    all_reviews = store.list_reviews(restaurant_id)
    if all_reviews:
        avg = sum(_safe_float(r["rating"]) for r in all_reviews) / len(all_reviews)
        # Blend with existing baseline count so seeded ratings stay realistic
        base_reviews = max(rest.get("review_count", 0) + 1, len(all_reviews))
        rest["review_count"] = base_reviews
        rest["rating"] = round((_safe_float(rest.get("rating", 4.5)) * 9 + avg) / 10, 1)
        rest["updated_at"] = utc_now_iso()
        store.save_restaurant(rest)

    return jsonify({"review": review, "restaurant": rest, "message": "Thanks for your review!"}), 201


# ---------------------------------------------------------------------------
# REST API — Cart
# ---------------------------------------------------------------------------

@app.route("/api/cart", methods=["GET"])
def api_get_cart():
    return jsonify(_build_cart_payload())


@app.route("/api/cart/items", methods=["POST"])
def api_add_cart_item():
    data = request.get_json(silent=True) or {}
    item_id = str(data.get("item_id", "")).strip()
    restaurant_id = str(data.get("restaurant_id", "")).strip() or None
    qty = max(1, min(20, _safe_int(data.get("quantity"), 1)))
    replace_cart = bool(data.get("replace_cart", False))

    menu_item = store.get_menu_item(item_id, restaurant_id=restaurant_id)
    if not menu_item:
        return jsonify({"error": "Dish not found."}), 404
    if not menu_item.get("is_available", True):
        return jsonify({"error": f"'{menu_item['name']}' is currently sold out."}), 409

    rest = store.get_restaurant(menu_item["restaurant_id"])
    if not rest:
        return jsonify({"error": "Restaurant not found."}), 404
    if not rest.get("is_open", True):
        return jsonify({"error": f"'{rest['name']}' is currently closed."}), 409

    cid = _get_cart_id()
    cart = store.get_cart(cid)

    # Single-restaurant cart enforcement (standard food delivery rule)
    if cart.get("items") and cart.get("restaurant_id") and cart["restaurant_id"] != rest["restaurant_id"]:
        if not replace_cart:
            return jsonify({
                "error": "Your cart contains items from another restaurant.",
                "code": "DIFFERENT_RESTAURANT",
                "current_restaurant": cart.get("restaurant_name"),
                "new_restaurant": rest["name"],
            }), 409
        cart = {"cart_id": cid, "restaurant_id": "", "restaurant_name": "", "items": [], "promo_code": ""}

    cart["restaurant_id"] = rest["restaurant_id"]
    cart["restaurant_name"] = rest["name"]

    found = False
    for existing in cart["items"]:
        if existing["item_id"] == menu_item["item_id"]:
            existing["quantity"] = min(20, _safe_int(existing["quantity"], 1) + qty)
            existing["price"] = menu_item["price"]
            found = True
            break
    if not found:
        cart["items"].append({
            "item_id": menu_item["item_id"],
            "name": menu_item["name"],
            "price": menu_item["price"],
            "quantity": qty,
            "is_veg": menu_item.get("is_veg", True),
            "image_url": menu_item.get("image_url", rest.get("image_url", "")),
        })

    store.save_cart(cart)
    return jsonify({**_build_cart_payload(cid), "message": f"Added {menu_item['name']} to your bag."})


@app.route("/api/cart/items/<item_id>", methods=["PUT"])
def api_update_cart_item(item_id: str):
    data = request.get_json(silent=True) or {}
    qty = _safe_int(data.get("quantity"), 0)
    cid = _get_cart_id()
    cart = store.get_cart(cid)

    if qty <= 0:
        cart["items"] = [i for i in cart["items"] if i["item_id"] != item_id]
    else:
        for existing in cart["items"]:
            if existing["item_id"] == item_id:
                existing["quantity"] = min(20, qty)
                break

    if not cart["items"]:
        store.clear_cart(cid)
    else:
        store.save_cart(cart)
    return jsonify(_build_cart_payload(cid))


@app.route("/api/cart/items/<item_id>", methods=["DELETE"])
def api_remove_cart_item(item_id: str):
    cid = _get_cart_id()
    cart = store.get_cart(cid)
    cart["items"] = [i for i in cart["items"] if i["item_id"] != item_id]
    if not cart["items"]:
        store.clear_cart(cid)
    else:
        store.save_cart(cart)
    return jsonify(_build_cart_payload(cid))


@app.route("/api/cart", methods=["DELETE"])
def api_clear_cart():
    cid = _get_cart_id()
    store.clear_cart(cid)
    return jsonify({**_build_cart_payload(cid), "message": "Cart cleared."})


@app.route("/api/cart/promo", methods=["POST"])
def api_apply_promo():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip().upper()
    cid = _get_cart_id()
    cart = store.get_cart(cid)
    if not cart.get("items"):
        return jsonify({"error": "Add items to your bag before applying a promo code."}), 400

    rest = store.get_restaurant(cart.get("restaurant_id", ""))
    fee_base = _safe_float(rest.get("delivery_fee", 30)) if rest else 30.0
    check = _calc_bill(cart["items"], fee_base, code)
    if code and check["promo_error"]:
        return jsonify({"error": check["promo_error"]}), 400

    cart["promo_code"] = check["promo_code"]
    store.save_cart(cart)
    msg = f"Promo {check['promo_code']} applied!" if check["promo_code"] else "Promo code removed."
    return jsonify({**_build_cart_payload(cid), "message": msg})


# ---------------------------------------------------------------------------
# REST API — Orders & SNS Event Triggers
# ---------------------------------------------------------------------------

@app.route("/api/orders", methods=["GET"])
def api_list_orders():
    status = request.args.get("status", "all")
    scope = request.args.get("scope", "")
    user = _get_current_user()
    if scope == "all" or (user and user.get("role") in {"partner", "admin"}):
        orders = store.list_orders(status=status)
    elif user:
        orders = store.list_orders(user_id=user["user_id"], status=status)
    else:
        orders = store.list_orders(user_id=session.get("guest_order_owner", "usr_ananya"), status=status)
    return jsonify({"orders": orders, "count": len(orders)})


@app.route("/api/orders/<order_id>", methods=["GET"])
def api_get_order(order_id: str):
    order = store.get_order(order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    notifications = store.list_notifications(order_id=order_id)
    return jsonify({"order": order, "notifications": notifications})


@app.route("/api/orders", methods=["POST"])
def api_place_order():
    data = request.get_json(silent=True) or {}
    cid = _get_cart_id()
    cart = store.get_cart(cid)

    if not cart.get("items"):
        return jsonify({"error": "Your cart is empty. Add delicious dishes before checking out."}), 400

    rest = store.get_restaurant(cart["restaurant_id"])
    if not rest:
        return jsonify({"error": "The selected restaurant is no longer available."}), 404
    if not rest.get("is_open", True):
        return jsonify({"error": f"'{rest['name']}' is currently closed."}), 409

    user = _get_current_user()
    customer_name = str(data.get("customer_name") or (user["name"] if user else "")).strip()
    customer_email = str(data.get("customer_email") or (user["email"] if user else "")).strip().lower()
    customer_phone = str(data.get("customer_phone") or (user.get("phone") if user else "")).strip()
    delivery_address = str(data.get("delivery_address", "")).strip()
    payment_method = str(data.get("payment_method", "UPI")).strip()
    instructions = str(data.get("instructions", "")).strip()
    tip = _safe_float(data.get("tip"), 0.0)
    promo_code = str(data.get("promo_code") or cart.get("promo_code") or "").strip().upper()

    if len(customer_name) < 2:
        return jsonify({"error": "Please provide your name for delivery."}), 400
    if not EMAIL_RE.match(customer_email):
        return jsonify({"error": "Please enter a valid email for order notifications."}), 400
    if len(delivery_address) < 8:
        return jsonify({"error": "Please enter a complete delivery address."}), 400
    if payment_method not in {"UPI", "Card", "Cash on Delivery"}:
        payment_method = "UPI"

    # Re-verify item prices & availability from authoritative store
    order_items = []
    for ci in cart["items"]:
        m = store.get_menu_item(ci["item_id"], restaurant_id=rest["restaurant_id"])
        if not m or not m.get("is_available", True):
            return jsonify({"error": f"'{ci['name']}' is no longer available. Please update your bag."}), 409
        order_items.append({
            "item_id": m["item_id"],
            "name": m["name"],
            "price": m["price"],
            "quantity": max(1, _safe_int(ci.get("quantity"), 1)),
            "is_veg": m.get("is_veg", True),
        })

    bill = _calc_bill(order_items, _safe_float(rest.get("delivery_fee", 30)), promo_code, tip)
    if bill["subtotal"] < _safe_float(rest.get("min_order", 0)):
        return jsonify({
            "error": f"Minimum order for {rest['name']} is ₹{int(rest['min_order'])}."
        }), 400

    order_id = _make_order_id()
    now_iso = utc_now_iso()
    owner_id = user["user_id"] if user else f"guest_{session.get('cart_id', uuid.uuid4().hex[:8])}"
    session["guest_order_owner"] = owner_id

    order = {
        "order_id": order_id,
        "user_id": owner_id,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "customer_phone": customer_phone,
        "restaurant_id": rest["restaurant_id"],
        "restaurant_name": rest["name"],
        "items": order_items,
        "subtotal": bill["subtotal"],
        "discount": bill["discount"],
        "delivery_fee": bill["delivery_fee"],
        "tax": bill["tax"],
        "tip": bill["tip"],
        "total": bill["total"],
        "promo_code": bill["promo_code"],
        "payment_method": payment_method,
        "delivery_address": delivery_address,
        "instructions": instructions,
        "status": "Placed",
        "status_history": [
            {"status": "Placed", "timestamp": now_iso, "note": "Order received & queued for kitchen confirmation"}
        ],
        "rider": None,
        "eta_minutes": _safe_int(rest.get("delivery_time_min"), 25),
        "cancel_reason": "",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    store.save_order(order)
    store.clear_cart(cid)

    item_summary = ", ".join(f"{i['quantity']}x {i['name']}" for i in order_items)
    notif = store.publish_sns(
        event_type="ORDER_PLACED",
        order_id=order_id,
        recipient=customer_email,
        subject=f"[byte&bite] Order Placed #{order_id}",
        message=(
            f"Hi {customer_name}, your order from {rest['name']} ({item_summary}) "
            f"totaling ₹{bill['total']:.2f} has been placed! Estimated delivery: {order['eta_minutes']} mins."
        ),
        attributes={
            "restaurant": rest["name"],
            "total_inr": f"{bill['total']:.2f}",
            "payment_method": payment_method,
        },
    )

    return jsonify({
        "order": order,
        "notification": notif,
        "message": f"Order {order_id} placed successfully!",
    }), 201


@app.route("/api/orders/<order_id>/status", methods=["PUT"])
def api_update_order_status(order_id: str):
    order = store.get_order(order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404

    data = request.get_json(silent=True) or {}
    new_status = str(data.get("status", "")).strip()
    note = str(data.get("note", "")).strip()
    if new_status not in ALL_ORDER_STATUSES:
        return jsonify({"error": f"Invalid status. Allowed: {', '.join(ALL_ORDER_STATUSES)}"}), 400
    if order["status"] in {"Delivered", "Cancelled"} and new_status != order["status"]:
        return jsonify({"error": f"Cannot update an order that is already {order['status']}."}), 409

    now_iso = utc_now_iso()
    order["status"] = new_status
    order["updated_at"] = now_iso

    event_map = {
        "Placed": ("ORDER_PLACED", "Order Received", f"Order #{order_id} is queued."),
        "Confirmed": ("ORDER_CONFIRMED", "Order Accepted", f"{order['restaurant_name']} confirmed your order #{order_id}."),
        "Preparing": ("ORDER_PREPARING", "Kitchen is Cooking", f"{order['restaurant_name']} is preparing your meal fresh."),
        "Out for Delivery": ("ORDER_OUT_FOR_DELIVERY", "Out for Delivery", f"Your byte&bite order #{order_id} is on the way!"),
        "Delivered": ("ORDER_DELIVERED", "Order Delivered", f"Order #{order_id} from {order['restaurant_name']} has arrived. Enjoy!"),
        "Cancelled": ("ORDER_CANCELLED", "Order Cancelled", f"Order #{order_id} has been cancelled."),
    }

    if new_status == "Confirmed":
        order["eta_minutes"] = max(12, _safe_int(order.get("eta_minutes"), 24) - 2)
        default_note = f"Accepted by {order['restaurant_name']} kitchen"
    elif new_status == "Preparing":
        order["eta_minutes"] = max(10, _safe_int(order.get("eta_minutes"), 20) - 4)
        default_note = "Freshly cooking your items"
    elif new_status == "Out for Delivery":
        rider_idx = _safe_int(data.get("rider_index"), 0) % len(DEFAULT_RIDERS)
        rider = data.get("rider") if isinstance(data.get("rider"), dict) else DEFAULT_RIDERS[rider_idx]
        order["rider"] = rider
        order["eta_minutes"] = max(5, min(20, _safe_int(data.get("eta_minutes"), 11)))
        default_note = f"Picked up by {rider.get('name', 'Delivery Partner')}"
    elif new_status == "Delivered":
        order["eta_minutes"] = 0
        default_note = "Delivered safely at doorstep"
    elif new_status == "Cancelled":
        reason = str(data.get("reason", "Cancelled by kitchen")).strip() or "Cancelled by kitchen"
        order["cancel_reason"] = reason
        order["eta_minutes"] = 0
        default_note = f"Cancelled: {reason}"
    else:
        default_note = "Status updated"

    order.setdefault("status_history", []).append({
        "status": new_status,
        "timestamp": now_iso,
        "note": note or default_note,
    })
    store.save_order(order)

    ev_type, ev_title, ev_msg = event_map[new_status]
    if new_status == "Out for Delivery" and order.get("rider"):
        ev_msg = (
            f"{order['rider']['name']} ({order['rider']['vehicle']}) picked up your order "
            f"from {order['restaurant_name']}. ETA: ~{order['eta_minutes']} mins."
        )
    elif new_status == "Cancelled" and order.get("cancel_reason"):
        ev_msg = f"Order #{order_id} was cancelled. Reason: {order['cancel_reason']}."

    notif = store.publish_sns(
        event_type=ev_type,
        order_id=order_id,
        recipient=order.get("customer_email", "customer@bytebite.app"),
        subject=f"[byte&bite] {ev_title} #{order_id}",
        message=ev_msg,
        attributes={
            "status": new_status,
            "restaurant": order.get("restaurant_name", ""),
            "eta_minutes": str(order.get("eta_minutes", 0)),
        },
    )

    return jsonify({
        "order": order,
        "notification": notif,
        "message": f"Order {order_id} moved to {new_status}.",
    })


@app.route("/api/orders/<order_id>/cancel", methods=["POST"])
def api_cancel_order(order_id: str):
    order = store.get_order(order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    if order["status"] not in {"Placed", "Confirmed"}:
        return jsonify({
            "error": f"Orders can only be cancelled while Placed or Confirmed (current: {order['status']})."
        }), 409

    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason", "Changed my mind")).strip() or "Changed my mind"
    now_iso = utc_now_iso()
    order["status"] = "Cancelled"
    order["cancel_reason"] = reason
    order["eta_minutes"] = 0
    order["updated_at"] = now_iso
    order.setdefault("status_history", []).append({
        "status": "Cancelled",
        "timestamp": now_iso,
        "note": f"Cancelled by customer: {reason}",
    })
    store.save_order(order)

    notif = store.publish_sns(
        event_type="ORDER_CANCELLED",
        order_id=order_id,
        recipient=order.get("customer_email", "customer@bytebite.app"),
        subject=f"[byte&bite] Order Cancelled #{order_id}",
        message=f"Your order #{order_id} from {order['restaurant_name']} was cancelled. Reason: {reason}.",
        attributes={"reason": reason, "restaurant": order.get("restaurant_name", "")},
    )
    return jsonify({"order": order, "notification": notif, "message": "Order cancelled and notification sent."})


@app.route("/api/orders/<order_id>/reorder", methods=["POST"])
def api_reorder(order_id: str):
    order = store.get_order(order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    rest = store.get_restaurant(order["restaurant_id"])
    if not rest:
        return jsonify({"error": "Restaurant is no longer available."}), 404

    cid = _get_cart_id()
    cart_items = []
    skipped = []
    for oi in order.get("items", []):
        m = store.get_menu_item(oi["item_id"], restaurant_id=rest["restaurant_id"])
        if m and m.get("is_available", True):
            cart_items.append({
                "item_id": m["item_id"],
                "name": m["name"],
                "price": m["price"],
                "quantity": max(1, _safe_int(oi.get("quantity"), 1)),
                "is_veg": m.get("is_veg", True),
                "image_url": m.get("image_url", rest.get("image_url", "")),
            })
        else:
            skipped.append(oi["name"])

    if not cart_items:
        return jsonify({"error": "None of the dishes from that order are currently available."}), 409

    store.save_cart({
        "cart_id": cid,
        "restaurant_id": rest["restaurant_id"],
        "restaurant_name": rest["name"],
        "items": cart_items,
        "promo_code": "",
    })
    msg = f"Loaded {len(cart_items)} dish(es) from {rest['name']} into your bag."
    if skipped:
        msg += f" Unavailable: {', '.join(skipped)}."
    return jsonify({**_build_cart_payload(cid), "message": msg})


# ---------------------------------------------------------------------------
# REST API — SNS Notifications
# ---------------------------------------------------------------------------

@app.route("/api/notifications", methods=["GET"])
def api_list_notifications():
    event_type = request.args.get("event_type", "all")
    order_id = request.args.get("order_id", "").strip() or None
    notifications = store.list_notifications(order_id=order_id, event_type=event_type)
    return jsonify({
        "notifications": notifications,
        "count": len(notifications),
        "mode": store.mode,
        "sns_topic_arn": SNS_TOPIC_ARN or f"arn:aws:sns:{AWS_REGION}:000000000000:bytebite-order-events",
    })


@app.route("/api/notifications/test", methods=["POST"])
def api_test_notification():
    data = request.get_json(silent=True) or {}
    subject = str(data.get("subject", "[byte&bite] Test SNS Connectivity Alert")).strip()
    message = str(
        data.get(
            "message",
            "This is a verification alert triggered from the byte&bite Cloud & SNS Console.",
        )
    ).strip()
    recipient = str(data.get("recipient", "ops@bytebite.app")).strip() or "ops@bytebite.app"

    notif = store.publish_sns(
        event_type="TEST_ALERT",
        order_id="",
        recipient=recipient,
        subject=subject,
        message=message,
        attributes={"source": "cloud_console", "mode": store.mode},
    )
    return jsonify({"notification": notif, "message": f"SNS event processed ({notif['status']})."}), 201


@app.route("/api/notifications/<notification_id>", methods=["DELETE"])
def api_delete_notification(notification_id: str):
    if not store.delete_notification(notification_id):
        return jsonify({"error": "Notification not found."}), 404
    return jsonify({"message": "Notification removed."})


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint or resource not found."}), 404
    return render_template("error.html", code=404, title="Page Not Found", message="We couldn't find that dish or page on byte&bite."), 404


@app.errorhandler(500)
def handle_500(err):
    logger.exception("Unhandled server error: %s", err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error. Please try again."}), 500
    return render_template("error.html", code=500, title="Something Went Wrong", message="Our kitchen hit a snag. Please try again in a moment."), 500


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    logger.info("Starting byte&bite | mode=%s | http://%s:%d", store.mode, host, port)
    app.run(host=host, port=port, debug=debug, use_reloader=debug)
