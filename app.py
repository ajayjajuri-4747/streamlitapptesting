# import streamlit as st

# st.title("Hello Streamlit 👋")
# st.write("My first Streamlit app"

import json
import streamlit as st

st.title("JSON File Viewer")

# Read JSON file
with open("count_store.json", "r") as f:
    data = json.load(f)

# Display JSON nicely
st.subheader("Raw JSON")
st.json(data)

# Display individual fields (optional)
st.subheader("Parsed Data")
st.write("Date:", data.get("date"))
st.write("Count:", data.get("count"))

