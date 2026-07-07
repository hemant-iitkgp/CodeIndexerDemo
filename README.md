# 1. Clone
git clone https://github.com/hemant-iitkgp/CodeIndexerDemo.git
cd CodeIndexerDemo

# 2. Create virtual environment
python -m venv .venv

# 3. Activate it
# Windows:
.venv\Scripts\activate
# Mac/Linux:
source .venv/bin/activate

# 4. Install dependencies
pip install -r requirements.txt

# 5. (eval scripts only) Install extra deps
pip install datasets google-genai
