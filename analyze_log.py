"""
Quick script to analyze the claude_prompts_log.txt file.

Shows:
- Total API calls
- Call types (initial, retry-incomplete, retry-syntax)
- Average prompt lengths
- Token usage patterns

Usage: python analyze_log.py
"""

import os
import re
from pathlib import Path


def analyze_log(log_file="claude_prompts_log.txt"):
    """Analyze the prompt log file and print statistics."""
    
    if not os.path.exists(log_file):
        print(f"Error: {log_file} not found.")
        print("Run test_capture_prompts.py first to generate the log.")
        return
    
    with open(log_file, "r", encoding="utf-8") as f:
        content = f.read()
    
    # Extract total calls
    total_match = re.search(r"Total API Calls?: (\d+)", content)
    total_calls = int(total_match.group(1)) if total_match else 0
    
    # Count call types by context
    contexts = {
        "Initial LaTeX generation": 0,
        "Retry: Complete truncated code": 0,
        "Retry: Fix syntax errors": 0,
        "Prompt expansion": 0,
    }
    
    for line in content.split("\n"):
        for ctx in contexts.keys():
            if ctx in line:
                contexts[ctx] += 1
                break
    
    # Extract token counts
    token_matches = re.findall(r"Max Tokens:\s+(\d+)", content)
    tokens = [int(t) for t in token_matches]
    
    # Extract prompt lengths (approximate by counting characters between markers)
    prompt_sections = re.findall(
        r"--- USER PROMPT.*?\n(.*?)\n--- END",
        content,
        re.DOTALL
    )
    prompt_lengths = [len(p) for p in prompt_sections]
    
    # Print analysis
    print("="*80)
    print("CLAUDE PROMPTS LOG ANALYSIS")
    print("="*80)
    print()
    print(f"Log file:     {os.path.abspath(log_file)}")
    print(f"Total calls:  {total_calls}")
    print()
    
    print("Call breakdown:")
    for ctx, count in contexts.items():
        if count > 0:
            print(f"  - {ctx}: {count}")
    print()
    
    if tokens:
        print("Token usage:")
        print(f"  - Average max_tokens: {sum(tokens) // len(tokens)}")
        print(f"  - Min: {min(tokens)}, Max: {max(tokens)}")
        print()
    
    if prompt_lengths:
        print("Prompt sizes:")
        print(f"  - Average prompt length: {sum(prompt_lengths) // len(prompt_lengths):,} chars")
        print(f"  - Shortest: {min(prompt_lengths):,} chars")
        print(f"  - Longest: {max(prompt_lengths):,} chars")
        print()
    
    # Detect retry patterns
    if contexts["Retry: Complete truncated code"] > 0:
        print("⚠️  Truncation detected:")
        print(f"   {contexts['Retry: Complete truncated code']} retry attempt(s) to complete code")
        print("   → Consider increasing max_tokens")
        print()
    
    if contexts["Retry: Fix syntax errors"] > 0:
        print("⚠️  Syntax errors detected:")
        print(f"   {contexts['Retry: Fix syntax errors']} retry attempt(s) to fix compilation errors")
        print("   → Review error logs in the detailed log file")
        print()
    
    if total_calls == 1:
        print("✓ Success on first attempt - no retries needed!")
        print()
    
    print("="*80)
    print(f"See full details in: {log_file}")
    print("="*80)


if __name__ == "__main__":
    analyze_log()
