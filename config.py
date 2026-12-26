import os
import secrets as _secrets
try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args, **kwargs):
        pass

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# Complete catalog of 28 Indian States and 8 Union Territories with major cities
INDIA_STATES_AND_UTS = {
    "Andhra Pradesh": ["Visakhapatnam", "Vijayawada", "Guntur", "Tirupati", "Nellore"],
    "Arunachal Pradesh": ["Itanagar", "Naharlagun", "Pasighat", "Tawang"],
    "Assam": ["Guwahati", "Silchar", "Dibrugarh", "Jorhat", "Tezpur"],
    "Bihar": ["Patna", "Gaya", "Muzaffarpur", "Bhagalpur", "Darbhanga"],
    "Chhattisgarh": ["Raipur", "Bhilai", "Bilaspur", "Korba", "Durg"],
    "Goa": ["Panaji", "Margao", "Vasco da Gama", "Mapusa"],
    "Gujarat": ["Ahmedabad", "Surat", "Vadodara", "Rajkot", "Gandhinagar"],
    "Haryana": ["Gurugram", "Faridabad", "Panipat", "Ambala", "Karnal"],
    "Himachal Pradesh": ["Shimla", "Manali", "Dharamshala", "Solan", "Mandi"],
    "Jharkhand": ["Ranchi", "Jamshedpur", "Dhanbad", "Bokaro", "Hazaribagh"],
    "Karnataka": ["Bengaluru", "Mysuru", "Mangaluru", "Hubballi", "Belagavi"],
    "Kerala": ["Kochi", "Thiruvananthapuram", "Kozhikode", "Thrissur", "Kollam"],
    "Madhya Pradesh": ["Indore", "Bhopal", "Jabalpur", "Gwalior", "Ujjain"],
    "Maharashtra": ["Mumbai", "Pune", "Nagpur", "Nashik", "Thane"],
    "Manipur": ["Imphal", "Thoubal", "Bishnupur", "Churachandpur"],
    "Meghalaya": ["Shillong", "Tura", "Jowai", "Nongpoh"],
    "Mizoram": ["Aizawl", "Lunglei", "Champhai", "Serchhip"],
    "Nagaland": ["Kohima", "Dimapur", "Mokokchung", "Tuensang"],
    "Odisha": ["Bhubaneswar", "Cuttack", "Rourkela", "Puri", "Sambalpur"],
    "Punjab": ["Ludhiana", "Amritsar", "Jalandhar", "Patiala", "Mohali"],
    "Rajasthan": ["Jaipur", "Jodhpur", "Udaipur", "Kota", "Ajmer"],
    "Sikkim": ["Gangtok", "Namchi", "Gyalshing", "Mangan"],
    "Tamil Nadu": ["Chennai", "Coimbatore", "Madurai", "Tiruchirappalli", "Salem"],
    "Telangana": ["Hyderabad", "Warangal", "Nizamabad", "Karimnagar", "Khammam"],
    "Tripura": ["Agartala", "Udaipur", "Dharmanagar", "Kailashahar"],
    "Uttar Pradesh": ["Meerut", "Ghaziabad", "Noida", "Lucknow", "Kanpur", "Agra", "Varanasi", "Prayagraj"],
    "Uttarakhand": ["Dehradun", "Haridwar", "Rishikesh", "Haldwani", "Nainital"],
    "West Bengal": ["Kolkata", "Howrah", "Siliguri", "Durgapur", "Asansol"],
    # 8 Union Territories
    "Andaman and Nicobar Islands": ["Port Blair", "Diglipur", "Mayabunder"],
    "Chandigarh": ["Chandigarh"],
    "Dadra and Nagar Haveli and Daman and Diu": ["Daman", "Silvassa", "Diu"],
    "Delhi": ["New Delhi", "Dwarka", "Rohini", "Saket", "South Delhi"],
    "Jammu and Kashmir": ["Srinagar", "Jammu", "Anantnag", "Baramulla"],
    "Ladakh": ["Leh", "Kargil"],
    "Lakshadweep": ["Kavaratti", "Agatti"],
    "Puducherry": ["Puducherry", "Karaikal", "Mahe", "Yanam"],
}

CITY_COORDINATES = [
    # Andhra Pradesh
    {"state": "Andhra Pradesh", "city": "Visakhapatnam", "lat": 17.6868, "lng": 83.2185},
    {"state": "Andhra Pradesh", "city": "Vijayawada", "lat": 16.5062, "lng": 80.6480},
    {"state": "Andhra Pradesh", "city": "Guntur", "lat": 16.3067, "lng": 80.4365},
    {"state": "Andhra Pradesh", "city": "Tirupati", "lat": 13.6288, "lng": 79.4192},
    {"state": "Andhra Pradesh", "city": "Nellore", "lat": 14.4426, "lng": 79.9865},
    # Arunachal Pradesh
    {"state": "Arunachal Pradesh", "city": "Itanagar", "lat": 27.0844, "lng": 93.6053},
    {"state": "Arunachal Pradesh", "city": "Naharlagun", "lat": 27.1045, "lng": 93.6952},
    {"state": "Arunachal Pradesh", "city": "Pasighat", "lat": 28.0669, "lng": 95.3263},
    {"state": "Arunachal Pradesh", "city": "Tawang", "lat": 27.5861, "lng": 91.8594},
    # Assam
    {"state": "Assam", "city": "Guwahati", "lat": 26.1445, "lng": 91.7362},
    {"state": "Assam", "city": "Silchar", "lat": 24.8333, "lng": 92.7789},
    {"state": "Assam", "city": "Dibrugarh", "lat": 27.4728, "lng": 94.9120},
    {"state": "Assam", "city": "Jorhat", "lat": 26.7509, "lng": 94.2037},
    {"state": "Assam", "city": "Tezpur", "lat": 26.6528, "lng": 92.7926},
    # Bihar
    {"state": "Bihar", "city": "Patna", "lat": 25.5941, "lng": 85.1376},
    {"state": "Bihar", "city": "Gaya", "lat": 24.7914, "lng": 85.0002},
    {"state": "Bihar", "city": "Muzaffarpur", "lat": 26.1209, "lng": 85.3647},
    {"state": "Bihar", "city": "Bhagalpur", "lat": 25.2425, "lng": 86.9842},
    {"state": "Bihar", "city": "Darbhanga", "lat": 26.1542, "lng": 85.8918},
    # Chhattisgarh
    {"state": "Chhattisgarh", "city": "Raipur", "lat": 21.2514, "lng": 81.6296},
    {"state": "Chhattisgarh", "city": "Bhilai", "lat": 21.1938, "lng": 81.3509},
    {"state": "Chhattisgarh", "city": "Bilaspur", "lat": 22.0797, "lng": 82.1409},
    {"state": "Chhattisgarh", "city": "Korba", "lat": 22.3595, "lng": 82.7501},
    {"state": "Chhattisgarh", "city": "Durg", "lat": 21.1904, "lng": 81.2849},
    # Goa
    {"state": "Goa", "city": "Panaji", "lat": 15.4909, "lng": 73.8278},
    {"state": "Goa", "city": "Margao", "lat": 15.2832, "lng": 73.9862},
    {"state": "Goa", "city": "Vasco da Gama", "lat": 15.3982, "lng": 73.8113},
    {"state": "Goa", "city": "Mapusa", "lat": 15.5937, "lng": 73.8142},
    # Gujarat
    {"state": "Gujarat", "city": "Ahmedabad", "lat": 23.0225, "lng": 72.5714},
    {"state": "Gujarat", "city": "Surat", "lat": 21.1702, "lng": 72.8311},
    {"state": "Gujarat", "city": "Vadodara", "lat": 22.3072, "lng": 73.1812},
    {"state": "Gujarat", "city": "Rajkot", "lat": 22.3039, "lng": 70.8022},
    {"state": "Gujarat", "city": "Gandhinagar", "lat": 23.2156, "lng": 72.6369},
    # Haryana
    {"state": "Haryana", "city": "Gurugram", "lat": 28.4595, "lng": 77.0266},
    {"state": "Haryana", "city": "Faridabad", "lat": 28.4089, "lng": 77.3178},
    {"state": "Haryana", "city": "Panipat", "lat": 29.3909, "lng": 76.9635},
    {"state": "Haryana", "city": "Ambala", "lat": 30.3782, "lng": 76.7767},
    {"state": "Haryana", "city": "Karnal", "lat": 29.6857, "lng": 76.9905},
    # Himachal Pradesh
    {"state": "Himachal Pradesh", "city": "Shimla", "lat": 31.1048, "lng": 77.1734},
    {"state": "Himachal Pradesh", "city": "Manali", "lat": 32.2432, "lng": 77.1892},
    {"state": "Himachal Pradesh", "city": "Dharamshala", "lat": 32.2190, "lng": 76.3234},
    {"state": "Himachal Pradesh", "city": "Solan", "lat": 30.9084, "lng": 77.0999},
    {"state": "Himachal Pradesh", "city": "Mandi", "lat": 31.7087, "lng": 76.9320},
    # Jharkhand
    {"state": "Jharkhand", "city": "Ranchi", "lat": 23.3441, "lng": 85.3096},
    {"state": "Jharkhand", "city": "Jamshedpur", "lat": 22.8046, "lng": 86.2029},
    {"state": "Jharkhand", "city": "Dhanbad", "lat": 23.7957, "lng": 86.4304},
    {"state": "Jharkhand", "city": "Bokaro", "lat": 23.6693, "lng": 86.1511},
    {"state": "Jharkhand", "city": "Hazaribagh", "lat": 23.9925, "lng": 85.3637},
    # Karnataka
    {"state": "Karnataka", "city": "Bengaluru", "lat": 12.9716, "lng": 77.5946},
    {"state": "Karnataka", "city": "Mysuru", "lat": 12.2958, "lng": 76.6394},
    {"state": "Karnataka", "city": "Mangaluru", "lat": 12.9141, "lng": 74.8560},
    {"state": "Karnataka", "city": "Hubballi", "lat": 15.3647, "lng": 75.1240},
    {"state": "Karnataka", "city": "Belagavi", "lat": 15.8497, "lng": 74.4977},
    # Kerala
    {"state": "Kerala", "city": "Kochi", "lat": 9.9312, "lng": 76.2673},
    {"state": "Kerala", "city": "Thiruvananthapuram", "lat": 8.5241, "lng": 76.9366},
    {"state": "Kerala", "city": "Kozhikode", "lat": 11.2588, "lng": 75.7804},
    {"state": "Kerala", "city": "Thrissur", "lat": 10.5276, "lng": 76.2144},
    {"state": "Kerala", "city": "Kollam", "lat": 8.8932, "lng": 76.6141},
    # Madhya Pradesh
    {"state": "Madhya Pradesh", "city": "Indore", "lat": 22.7196, "lng": 75.8577},
    {"state": "Madhya Pradesh", "city": "Bhopal", "lat": 23.2599, "lng": 77.4126},
    {"state": "Madhya Pradesh", "city": "Jabalpur", "lat": 23.1815, "lng": 79.9864},
    {"state": "Madhya Pradesh", "city": "Gwalior", "lat": 26.2183, "lng": 78.1828},
    {"state": "Madhya Pradesh", "city": "Ujjain", "lat": 23.1765, "lng": 75.7885},
    # Maharashtra
    {"state": "Maharashtra", "city": "Mumbai", "lat": 19.0760, "lng": 72.8777},
    {"state": "Maharashtra", "city": "Pune", "lat": 18.5204, "lng": 73.8567},
    {"state": "Maharashtra", "city": "Nagpur", "lat": 21.1458, "lng": 79.0882},
    {"state": "Maharashtra", "city": "Nashik", "lat": 19.9975, "lng": 73.7898},
    {"state": "Maharashtra", "city": "Thane", "lat": 19.2183, "lng": 72.9781},
    # Manipur
    {"state": "Manipur", "city": "Imphal", "lat": 24.8170, "lng": 93.9368},
    {"state": "Manipur", "city": "Thoubal", "lat": 24.6378, "lng": 93.9985},
    {"state": "Manipur", "city": "Bishnupur", "lat": 24.6290, "lng": 93.7676},
    {"state": "Manipur", "city": "Churachandpur", "lat": 24.3333, "lng": 93.6833},
    # Meghalaya
    {"state": "Meghalaya", "city": "Shillong", "lat": 25.5788, "lng": 91.8933},
    {"state": "Meghalaya", "city": "Tura", "lat": 25.5141, "lng": 90.2024},
    {"state": "Meghalaya", "city": "Jowai", "lat": 25.4480, "lng": 92.2030},
    {"state": "Meghalaya", "city": "Nongpoh", "lat": 25.9022, "lng": 91.8778},
    # Mizoram
    {"state": "Mizoram", "city": "Aizawl", "lat": 23.7271, "lng": 92.7176},
    {"state": "Mizoram", "city": "Lunglei", "lat": 22.8883, "lng": 92.7347},
    {"state": "Mizoram", "city": "Champhai", "lat": 23.4566, "lng": 93.3282},
    {"state": "Mizoram", "city": "Serchhip", "lat": 23.3106, "lng": 92.8492},
    # Nagaland
    {"state": "Nagaland", "city": "Kohima", "lat": 25.6751, "lng": 94.1086},
    {"state": "Nagaland", "city": "Dimapur", "lat": 25.9091, "lng": 93.7266},
    {"state": "Nagaland", "city": "Mokokchung", "lat": 26.3227, "lng": 94.5235},
    {"state": "Nagaland", "city": "Tuensang", "lat": 26.2670, "lng": 94.8240},
    # Odisha
    {"state": "Odisha", "city": "Bhubaneswar", "lat": 20.2961, "lng": 85.8245},
    {"state": "Odisha", "city": "Cuttack", "lat": 20.4625, "lng": 85.8830},
    {"state": "Odisha", "city": "Rourkela", "lat": 22.2604, "lng": 84.8536},
    {"state": "Odisha", "city": "Puri", "lat": 19.8135, "lng": 85.8312},
    {"state": "Odisha", "city": "Sambalpur", "lat": 21.4669, "lng": 83.9812},
    # Punjab
    {"state": "Punjab", "city": "Ludhiana", "lat": 30.9010, "lng": 75.8573},
    {"state": "Punjab", "city": "Amritsar", "lat": 31.6340, "lng": 74.8723},
    {"state": "Punjab", "city": "Jalandhar", "lat": 31.3260, "lng": 75.5762},
    {"state": "Punjab", "city": "Patiala", "lat": 30.3398, "lng": 76.3869},
    {"state": "Punjab", "city": "Mohali", "lat": 30.7046, "lng": 76.7179},
    # Rajasthan
    {"state": "Rajasthan", "city": "Jaipur", "lat": 26.9124, "lng": 75.7873},
    {"state": "Rajasthan", "city": "Jodhpur", "lat": 26.2389, "lng": 73.0243},
    {"state": "Rajasthan", "city": "Udaipur", "lat": 24.5854, "lng": 73.7125},
    {"state": "Rajasthan", "city": "Kota", "lat": 25.2138, "lng": 75.8648},
    {"state": "Rajasthan", "city": "Ajmer", "lat": 26.4499, "lng": 74.6399},
    # Sikkim
    {"state": "Sikkim", "city": "Gangtok", "lat": 27.3389, "lng": 88.6065},
    {"state": "Sikkim", "city": "Namchi", "lat": 27.1669, "lng": 88.3635},
    {"state": "Sikkim", "city": "Gyalshing", "lat": 27.2896, "lng": 88.2542},
    {"state": "Sikkim", "city": "Mangan", "lat": 27.5096, "lng": 88.5222},
    # Tamil Nadu
    {"state": "Tamil Nadu", "city": "Chennai", "lat": 13.0827, "lng": 80.2707},
    {"state": "Tamil Nadu", "city": "Coimbatore", "lat": 11.0168, "lng": 76.9558},
    {"state": "Tamil Nadu", "city": "Madurai", "lat": 9.9252, "lng": 78.1198},
    {"state": "Tamil Nadu", "city": "Tiruchirappalli", "lat": 10.7905, "lng": 78.7047},
    {"state": "Tamil Nadu", "city": "Salem", "lat": 11.6643, "lng": 78.1460},
    # Telangana
    {"state": "Telangana", "city": "Hyderabad", "lat": 17.3850, "lng": 78.4867},
    {"state": "Telangana", "city": "Warangal", "lat": 17.9689, "lng": 79.5941},
    {"state": "Telangana", "city": "Nizamabad", "lat": 18.6725, "lng": 78.0941},
    {"state": "Telangana", "city": "Karimnagar", "lat": 18.4386, "lng": 79.1288},
    {"state": "Telangana", "city": "Khammam", "lat": 17.2473, "lng": 80.1514},
    # Tripura
    {"state": "Tripura", "city": "Agartala", "lat": 23.8315, "lng": 91.2868},
    {"state": "Tripura", "city": "Udaipur", "lat": 23.5333, "lng": 91.4833},
    {"state": "Tripura", "city": "Dharmanagar", "lat": 24.3667, "lng": 92.1667},
    {"state": "Tripura", "city": "Kailashahar", "lat": 24.3315, "lng": 92.0040},
    # Uttar Pradesh
    {"state": "Uttar Pradesh", "city": "Meerut", "lat": 28.9845, "lng": 77.7064},
    {"state": "Uttar Pradesh", "city": "Ghaziabad", "lat": 28.6692, "lng": 77.4538},
    {"state": "Uttar Pradesh", "city": "Noida", "lat": 28.5355, "lng": 77.3910},
    {"state": "Uttar Pradesh", "city": "Lucknow", "lat": 26.8467, "lng": 80.9462},
    {"state": "Uttar Pradesh", "city": "Kanpur", "lat": 26.4499, "lng": 80.3319},
    {"state": "Uttar Pradesh", "city": "Agra", "lat": 27.1767, "lng": 78.0081},
    {"state": "Uttar Pradesh", "city": "Varanasi", "lat": 25.3176, "lng": 82.9739},
    {"state": "Uttar Pradesh", "city": "Prayagraj", "lat": 25.4358, "lng": 81.8463},
    # Uttarakhand
    {"state": "Uttarakhand", "city": "Dehradun", "lat": 30.3165, "lng": 78.0322},
    {"state": "Uttarakhand", "city": "Haridwar", "lat": 29.9457, "lng": 78.1642},
    {"state": "Uttarakhand", "city": "Rishikesh", "lat": 30.0869, "lng": 78.2676},
    {"state": "Uttarakhand", "city": "Haldwani", "lat": 29.2183, "lng": 79.5130},
    {"state": "Uttarakhand", "city": "Nainital", "lat": 29.3919, "lng": 79.4542},
    # West Bengal
    {"state": "West Bengal", "city": "Kolkata", "lat": 22.5726, "lng": 88.3639},
    {"state": "West Bengal", "city": "Howrah", "lat": 22.5958, "lng": 88.2636},
    {"state": "West Bengal", "city": "Siliguri", "lat": 26.7271, "lng": 88.3953},
    {"state": "West Bengal", "city": "Durgapur", "lat": 23.5204, "lng": 87.3119},
    {"state": "West Bengal", "city": "Asansol", "lat": 23.6739, "lng": 86.9524},
    # 8 Union Territories
    {"state": "Andaman and Nicobar Islands", "city": "Port Blair", "lat": 11.6234, "lng": 92.7265},
    {"state": "Andaman and Nicobar Islands", "city": "Diglipur", "lat": 13.2640, "lng": 92.9793},
    {"state": "Andaman and Nicobar Islands", "city": "Mayabunder", "lat": 12.9234, "lng": 92.9006},
    {"state": "Chandigarh", "city": "Chandigarh", "lat": 30.7333, "lng": 76.7794},
    {"state": "Dadra and Nagar Haveli and Daman and Diu", "city": "Daman", "lat": 20.3974, "lng": 72.8328},
    {"state": "Dadra and Nagar Haveli and Daman and Diu", "city": "Silvassa", "lat": 20.2766, "lng": 73.0169},
    {"state": "Dadra and Nagar Haveli and Daman and Diu", "city": "Diu", "lat": 20.7144, "lng": 70.9874},
    {"state": "Delhi", "city": "New Delhi", "lat": 28.6139, "lng": 77.2090},
    {"state": "Delhi", "city": "Dwarka", "lat": 28.5921, "lng": 77.0460},
    {"state": "Delhi", "city": "Rohini", "lat": 28.7383, "lng": 77.0822},
    {"state": "Delhi", "city": "Saket", "lat": 28.5245, "lng": 77.2066},
    {"state": "Delhi", "city": "South Delhi", "lat": 28.5355, "lng": 77.2410},
    {"state": "Jammu and Kashmir", "city": "Srinagar", "lat": 34.0837, "lng": 74.7973},
    {"state": "Jammu and Kashmir", "city": "Jammu", "lat": 32.7266, "lng": 74.8570},
    {"state": "Jammu and Kashmir", "city": "Anantnag", "lat": 33.7311, "lng": 75.1487},
    {"state": "Jammu and Kashmir", "city": "Baramulla", "lat": 34.2090, "lng": 74.3436},
    {"state": "Ladakh", "city": "Leh", "lat": 34.1526, "lng": 77.5771},
    {"state": "Ladakh", "city": "Kargil", "lat": 34.5539, "lng": 76.1349},
    {"state": "Lakshadweep", "city": "Kavaratti", "lat": 10.5593, "lng": 72.6358},
    {"state": "Lakshadweep", "city": "Agatti", "lat": 10.8588, "lng": 72.1945},
    {"state": "Puducherry", "city": "Puducherry", "lat": 11.9416, "lng": 79.8083},
    {"state": "Puducherry", "city": "Karaikal", "lat": 10.9254, "lng": 79.8380},
    {"state": "Puducherry", "city": "Mahe", "lat": 11.7010, "lng": 75.5364},
    {"state": "Puducherry", "city": "Yanam", "lat": 16.7333, "lng": 82.2167},
]


def _resolve_secret_key():
    """Never fall back to a known key. Production must set SECRET_KEY."""
    key = (os.environ.get("SECRET_KEY") or "").strip()
    placeholders = {"", "replace-with-strong-random-secret-key", "slotnow-india-smart-queue-key-2026"}
    if key in placeholders or len(key) < 16:
        if os.environ.get("FLASK_ENV", "").strip().lower() == "production":
            raise RuntimeError("SECRET_KEY must be set to a strong random value (16+ chars) in production.")
        # Local/dev only: ephemeral key (sessions/QR signatures reset on restart).
        return _secrets.token_hex(32)
    return key


class Config:
    """Application configuration loaded from environment variables with safe defaults."""
    SECRET_KEY = _resolve_secret_key()
    # Demo data/accounts/login shortcuts exist ONLY when explicitly enabled.
    DEMO_MODE = os.environ.get("SLOTNOW_DEMO_MODE", "0").strip() == "1"
    FLASK_ENV = os.environ.get("FLASK_ENV", "development").strip().lower()
    # Optional first-admin bootstrap (used once, only if no admin exists).
    BOOTSTRAP_ADMIN_EMAIL = os.environ.get("SLOTNOW_ADMIN_EMAIL", "").strip().lower()
    BOOTSTRAP_ADMIN_PASSWORD = os.environ.get("SLOTNOW_ADMIN_PASSWORD", "")
    # Optional SMTP for password-reset emails.
    SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()
    INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
    # SLOTNOW_DB_PATH is the deployment-friendly name; DATABASE_PATH remains
    # supported for existing Render/local configuration. Serverless demo
    # deployments should point this at a writable ephemeral path such as
    # /tmp/slotnow.db. The local default is unchanged.
    DATABASE_PATH = (
        os.environ.get("SLOTNOW_DB_PATH", "").strip()
        or os.environ.get("DATABASE_PATH", "").strip()
        or os.path.join(INSTANCE_DIR, "database.db")
    )
    GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    PUBLIC_APP_URL = os.environ.get("PUBLIC_APP_URL", "").strip().rstrip("/")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV", "").strip().lower() == "production"
    INDIA_STATES_AND_UTS = INDIA_STATES_AND_UTS
    CITY_COORDINATES = CITY_COORDINATES
    DEFAULT_TIME_SLOTS = [
        "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
        "12:00", "12:30", "13:00", "13:30", "14:00", "14:30",
        "15:00", "15:30", "16:00", "16:30", "17:00", "17:30"
    ]
