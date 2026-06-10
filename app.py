import streamlit as st
from pydantic import BaseModel, Field
from typing import List
import os
import zipfile
import xml.etree.ElementTree as ET
import urllib.parse
import time
import docx
import codecs 
from google import genai
from google.genai import types

# ----------------------------------------------------------------------
# 1. Page Configuration & Setup
# ----------------------------------------------------------------------
st.set_page_config(page_title="FormatStudio IDML", page_icon="📐", layout="wide")

st.title("📐 FormatStudio: InDesign Engine")
st.caption("Extract IDML Styles -> AI Semantic Mapping -> Export Adobe Tagged Text")
st.markdown("---")

api_key = os.environ.get("GEMINI_API_KEY")

if not api_key:
    st.error("⚠️ API Key missing! Please set GEMINI_API_KEY in your terminal before running.")
    st.stop()

client = genai.Client(api_key=api_key)

# ----------------------------------------------------------------------
# 2. Define Data Structures
# ----------------------------------------------------------------------
class StyledParagraph(BaseModel):
    text: str = Field(description="The text snippet from the document.")
    assigned_style: str = Field(description="The exact style name assigned.")

class FormattingResult(BaseModel):
    formatted_document: List[StyledParagraph]

# ----------------------------------------------------------------------
# 3. Core Engine Functions
# ----------------------------------------------------------------------
def extract_styles_from_idml(uploaded_file):
    """Reads an .idml archive and extracts Paragraph Styles from Styles.xml"""
    styles_found = set()
    
    try:
        with zipfile.ZipFile(uploaded_file, 'r') as archive:
            # The Styles.xml file contains all typography data
            with archive.open('Resources/Styles.xml') as f:
                tree = ET.parse(f)
                root = tree.getroot()
                
                # Search for all ParagraphStyle nodes
                for style in root.iter('ParagraphStyle'):
                    name = style.get('Name')
                    
                    # Filter out Adobe's hidden internal styles (e.g., $ID/Normal)
                    if name and not name.startswith('$') and not name.startswith('['):
                        # IDML often URL-encodes names (e.g. GroupFolder%3aMyStyle)
                        clean_name = urllib.parse.unquote(name)
                        # If styles are in folders, just take the actual style name
                        final_name = clean_name.split(':')[-1]
                        styles_found.add(final_name)
    except Exception as e:
        st.error(f"Failed to read IDML. Ensure it is a valid .idml file. Error: {e}")
        
    if not styles_found:
        styles_found.add("Normal") # Fallback
        
    return list(styles_found)

def generate_adobe_tagged_text(structured_data):
    """Compiles the AI data into InDesign Tagged Text using strict UTF-16 LE with a forced BOM."""
    
    lines = ["<UNICODE-WIN>", "<v>11.4"]
    
    for block in structured_data.formatted_document:
        # Strip any weird invisible characters that might break Adobe's parser
        style_name = block.assigned_style.strip()
        text_content = block.text.replace("\n", " ").replace("\r", "")
        
        lines.append(f"<pstyle:{style_name}>{text_content}")
        
    # Combine everything using strict Windows carriage returns
    raw_text = "\r\n".join(lines)
    
    # Forcefully append the exact Little-Endian BOM that InDesign requires to parse Unicode tags
    return codecs.BOM_UTF16_LE + raw_text.encode('utf-16-le')

# ----------------------------------------------------------------------
# 4. Streamlit UI Layout
# ----------------------------------------------------------------------
col1, col2 = st.columns(2)

with col1:
    st.subheader("📥 Step 1: Upload Files")
    
    # Template must now be .idml
    template_file = st.file_uploader("1. Upload Reference (.idml)", type=["idml"], key="template")
    
    # We will use a simple text area for raw input to keep it clean, 
    # but you could easily adapt the docx extraction here again.
    raw_text = st.text_area("2. Paste Raw Unformatted Text:", height=250)
    
    if template_file and raw_text:
        trigger_process = st.button("Clone IDML Style", type="primary", use_container_width=True)
    else:
        trigger_process = False

with col2:
    st.markdown("<p style='font-size: 24px; font-weight: 300; margin-bottom: 10px;'>Output</p>", unsafe_allow_html=True)
    
    if trigger_process and template_file and raw_text:
        with st.spinner("Initializing typesetting engine..."):
            try:
                dynamic_styles = extract_styles_from_idml(template_file)
                
                # 1. CHUNKING: Split the massive document into paragraphs
                paragraphs = raw_text.split('\n\n')
                batch_size = 15 # Process 15 paragraphs per API call
                all_formatted_blocks = []
                total_batches = (len(paragraphs) + batch_size - 1) // batch_size
                
                # 2. UI: Set up the visual progress bar
                progress_bar = st.progress(0)
                status_text = st.empty()
                
                # 3. LOOP: Process one chunk at a time
                for i in range(0, len(paragraphs), batch_size):
                    batch_text = "\n\n".join(paragraphs[i:i+batch_size])
                    current_batch = (i // batch_size) + 1
                    
                    status_text.markdown(f"<p style='color: #9a9a9a;'>Processing section {current_batch} of {total_batches}...</p>", unsafe_allow_html=True)
                    
                    prompt = f"""
                    You are a typesetting engine. Break the following raw text into logical paragraphs.
                    Assign exactly ONE of these extracted InDesign styles to each section based on its semantic context: 
                    {dynamic_styles}
                    
                    Raw Text:
                    {batch_text}
                    """
                    
                    # 4. RETRY LOGIC: Handle API hiccups per chunk
                    max_retries = 3
                    for attempt in range(max_retries):
                        try:
                            response = client.models.generate_content(
                                model='gemini-2.5-flash',
                                contents=prompt,
                                config=types.GenerateContentConfig(
                                    response_mime_type="application/json",
                                    response_schema=FormattingResult,
                                    temperature=0.1,
                                )
                            )
                            # Success! Parse the chunk and add to master list
                            chunk_data = FormattingResult.model_validate_json(response.text)
                            all_formatted_blocks.extend(chunk_data.formatted_document)
                            break # Break the retry loop and move to the next chunk
                            
                        except Exception as api_error:
                            if "503" in str(api_error) and attempt < max_retries - 1:
                                status_text.markdown(f"<p style='color: #ff9900;'>Google servers busy. Retrying section {current_batch} (Attempt {attempt + 1})...</p>", unsafe_allow_html=True)
                                time.sleep(3)
                            else:
                                raise api_error # Crash if we run out of retries
                    
                    # Update visual progress bar
                    progress_percentage = min((i + batch_size) / len(paragraphs), 1.0)
                    progress_bar.progress(progress_percentage)
                
                # 5. COMPILE: We have all chunks, now build the final tagged text
                final_structured_data = FormattingResult(formatted_document=all_formatted_blocks)
                tagged_bytes = generate_adobe_tagged_text(final_structured_data)
                
                # Clean up the UI
                status_text.empty()
                progress_bar.empty()
                
                st.markdown("<p style='color: #a0e0ab;'>Processing complete. Tagged Text generated.</p>", unsafe_allow_html=True)
                
                st.download_button(
                    label="Download Adobe Tagged Text (.txt)",
                    data=tagged_bytes,
                    file_name="InDesign_Import_Ready.txt",
                    mime="text/plain",
                    use_container_width=True
                )
                
            except Exception as e:
                st.error(f"Error: {str(e)}")
    else:
        st.markdown("<p style='color: #6d6d6d;'>Awaiting reference file and raw copy.</p>", unsafe_allow_html=True)