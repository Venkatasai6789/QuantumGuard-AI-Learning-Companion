import os
import sys
import re
import subprocess
import json
import google.generativeai as genai
from django.conf import settings
from django.utils import timezone
from decouple import config

# --- Gemini Configuration ---
GEMINI_API_KEY = config('GEMINI_API_KEY', default='')
genai.configure(api_key=GEMINI_API_KEY)

def extract_video_id(url):
    """
    Extracts the video ID from various YouTube URL formats.
    """
    patterns = [
        r'(?:v=|\/)([0-9A-Za-z_-]{11}).*',
        r'(?:be\/)([0-9A-Za-z_-]{11}).*',
        r'(?:embed\/)([0-9A-Za-z_-]{11}).*',
        r'(?:v\/)([0-9A-Za-z_-]{11}).*'
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None

def fetch_transcript(video_url):
    """
    Fetches transcript using youtube-transcript-api directly.
    No external subprocess required!
    """
    video_id = extract_video_id(video_url)
    if not video_id:
        raise ValueError("Invalid YouTube URL")

    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        print(f"[YouTube API] Fetching transcript directly for ID: {video_id}")
        api = YouTubeTranscriptApi()
        transcript_list = api.fetch(video_id, languages=['en'])
        
        # Combine the transcript segments into a single plain text string
        full_transcript = " ".join(getattr(seg, 'text', seg.get('text') if isinstance(seg, dict) else '') for seg in transcript_list)
        return full_transcript
    except Exception as e:
        print(f"[YouTube API] Direct fetch failed: {e}. Attempting auto-sub fallback...")
        # Fallback to try fetching other languages or auto-generated transcripts if English (en) fails
        try:
            from youtube_transcript_api import YouTubeTranscriptApi
            api = YouTubeTranscriptApi()
            # Get list of all available transcripts
            transcript_list_obj = api.list(video_id)
            # Find an english or auto-generated english transcript
            transcript = transcript_list_obj.find_transcript(['en'])
            fetched_data = transcript.fetch()
            full_transcript = " ".join(getattr(seg, 'text', seg.get('text') if isinstance(seg, dict) else '') for seg in fetched_data)
            return full_transcript
        except Exception as e_fallback:
            print(f"[YouTube API] Fallback failed: {e_fallback}")
            raise RuntimeError(f"Could not extract YouTube transcript: {e_fallback}")

def generate_exam_content(transcript, difficulty='Intermediate', count=5, include_coding=True):
    """
    Uses Gemini to generate MCQs and Coding problems from transcript.
    Returns a list of questions in the format expected by FacultyExamCreate.
    """
    if not GEMINI_API_KEY:
        raise ValueError("Google Gemini API Key is missing. Please add GEMINI_API_KEY to your .env file and restart the server.")

    sys_instruct = "You are an expert academic professor specialized in software engineering and technical assessments."
    
    prompt = f"""
    Based on the following transcript of an educational video, generate {count} high-quality exam questions.
    
    Difficulty: {difficulty}
    Include Coding Challenges: {'Yes' if include_coding else 'No'}
    
    Transcript Content:
    {transcript[:15000]} 

    ---
    INSTRUCTIONS:
    1. Generate a mix of Multiple Choice Questions (MCQs) and Coding Challenges.
    2. If coding challenges are included, you MUST generate at least 1-2 coding challenges. Ensure the starterCode and solutionCode are complete, correct, and matching the programming language.
    3. Ensure all questions are directly derived from the concepts discussed in the transcript.
    4. Provide clear, concise descriptions.
    
    OUTPUT FORMAT (STRICT JSON):
    Return a JSON array of question objects. Each object MUST follow this structure:
    
    For MCQs:
    {{
        "id": "gen_mcq_unique_id",
        "type": "mcq",
        "text": "Question text here?",
        "points": 5,
        "options": [
            {{ "id": "opt1", "text": "Correct Option", "isCorrect": true }},
            {{ "id": "opt2", "text": "Wrong Option 1", "isCorrect": false }},
            {{ "id": "opt3", "text": "Wrong Option 2", "isCorrect": false }},
            {{ "id": "opt4", "text": "Wrong Option 3", "isCorrect": false }}
        ]
    }}
    
    For Coding Challenges:
    {{
        "id": "gen_coding_unique_id",
        "type": "coding",
        "text": "Detailed problem description. Implement a function that...",
        "points": 15,
        "language": "python",
        "starterCode": "def solution():\\n    # Write your code here\\n    pass",
        "solutionCode": "def solution():\\n    # Reference implementation\\n    return True",
        "testCases": [
            {{ "id": "tc1", "input": "input_val", "output": "expected_val", "isHidden": false }},
            {{ "id": "tc2", "input": "input_val2", "output": "expected_val2", "isHidden": true }}
        ]
    }}
    
    Ensure all JSON is valid and properly escaped. Do not include any text outside the JSON array.
    """
    
    safety_settings = [
        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
    ]

    try:
        # Models list to try sequentially to avoid quota-exhausted/rate-limit issues
        models_to_try = [
            'gemini-2.5-flash',
            'gemini-1.5-flash',
            'gemini-1.5-pro',
            'gemini-2.5-pro'
        ]
        
        text = None
        last_error = None
        
        for model_name in models_to_try:
            try:
                print(f"[Gemini AI] Attempting question generation using model: {model_name}...")
                model = genai.GenerativeModel(model_name, system_instruction=sys_instruct)
                response = model.generate_content(prompt, safety_settings=safety_settings)
                
                if response and response.text:
                    text = response.text
                    print(f"[Gemini AI] Successfully generated content using model: {model_name}")
                    break
            except Exception as ex:
                print(f"[Gemini AI] Model {model_name} failed: {ex}")
                last_error = ex
                
        if not text:
            raise RuntimeError(f"All Gemini candidate models failed to generate content. Last error: {last_error}")
            
        # Robust JSON extraction
        json_str = ""
        # Try finding array first
        array_match = re.search(r'\[\s*\{.*\}\s*\]', text, re.DOTALL)
        if array_match:
            json_str = array_match.group(0)
        else:
            # Try finding object wrapper
            object_match = re.search(r'\{\s*".*\}\s*', text, re.DOTALL)
            if object_match:
                json_str = object_match.group(0)
            else:
                # Fallback for code blocks
                if "```json" in text:
                    json_str = text.split("```json")[1].split("```")[0].strip()
                elif "```" in text:
                    json_str = text.split("```")[1].split("```")[0].strip()
                else:
                    json_str = text
            
        parsed_data = json.loads(json_str)
        questions = []
        
        # Robustly handle different response formats (dictionary wrappers vs direct lists)
        if isinstance(parsed_data, dict):
            if 'questions' in parsed_data:
                questions = parsed_data['questions']
            elif 'exam' in parsed_data and 'questions' in parsed_data['exam']:
                questions = parsed_data['exam']['questions']
            elif 'type' in parsed_data:
                questions = [parsed_data]
            else:
                # Try to extract the first list value found
                for val in parsed_data.values():
                    if isinstance(val, list) and len(val) > 0 and isinstance(val[0], dict):
                        questions = val
                        break
        elif isinstance(parsed_data, list):
            questions = parsed_data
            
        # Post-processing and strict normalization to guarantee all frontend keys exist
        current_timestamp = int(timezone.now().timestamp())
        for i, q in enumerate(questions):
            # Normalize ID
            if 'id' not in q or not q['id']:
                q['id'] = f"gen_{i}_{current_timestamp}"
                
            # MCQ Normalization
            if q.get('type') == 'mcq':
                if 'options' in q and isinstance(q['options'], list):
                    for opt_idx, opt in enumerate(q['options']):
                        if 'id' not in opt or not opt['id']:
                            opt['id'] = f"opt_{i}_{opt_idx}_{current_timestamp}"
                        if 'isCorrect' not in opt and 'is_correct' in opt:
                            opt['isCorrect'] = opt['is_correct']
                            
            # Coding Challenge Normalization
            elif q.get('type') == 'coding':
                # Normalise starter code key
                if 'starterCode' not in q and 'starter_code' in q:
                    q['starterCode'] = q['starter_code']
                if 'starterCode' not in q:
                    q['starterCode'] = "# Write your code here\npass"
                    
                # Normalise solution code key
                if 'solutionCode' not in q and 'solution_code' in q:
                    q['solutionCode'] = q['solution_code']
                if 'solutionCode' not in q:
                    q['solutionCode'] = ""
                    
                # Normalise test cases list key
                if 'testCases' not in q and 'test_cases' in q:
                    q['testCases'] = q['test_cases']
                if 'testCases' not in q:
                    q['testCases'] = []
                    
                # Normalise individual test cases
                if isinstance(q['testCases'], list):
                    for tc_idx, tc in enumerate(q['testCases']):
                        if 'id' not in tc or not tc['id']:
                            tc['id'] = f"tc_{i}_{tc_idx}_{current_timestamp}"
                        if 'input' not in tc and 'input_data' in tc:
                            tc['input'] = tc['input_data']
                        if 'output' not in tc and 'expected_output' in tc:
                            tc['output'] = tc['expected_output']
                        if 'isHidden' not in tc and 'is_hidden' in tc:
                            tc['isHidden'] = tc['is_hidden']
                            
        return questions
    except Exception as e:
        print(f"Error generating/parsing Gemini response: {e}")
        import traceback
        print(traceback.format_exc())
        return []