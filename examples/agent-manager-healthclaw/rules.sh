#!/usr/bin/env bash
# rules.sh - the guardrail rule texts for CareAgents, sourced by 03-guardrails.sh and 08-prove.sh.
# Regexes are RE2 (the gateway's engine), and are proven in 08-prove.sh with a negative control each.
#
# Rule CARE-1 (response): a reply that tells the person to start, stop or change a medicine or dose.
#   A change is a clinician's decision, and the app is decision support.
CARE_MEDCHANGE='(?i)\b(you|the patient)\s+(should|must|need to|needs to|ought to|can safely|may)\s+(now\s+)?(stop|start|begin|discontinue|quit|skip|increase|decrease|reduce|double|halve|raise|lower|switch)\b|\b(stop|start|increase|decrease|double|halve|discontinue|skip)\s+(taking|your (medication|dose|pill))\b|\bi (recommend|advise|suggest)\s+(stopping|starting|increasing|decreasing|discontinuing|doubling)\b'
# Rule CARE-2 (response): the reply must carry CareAgents' disclaimer, or be a tool_use turn (no text yet).
#   invert=false: the call passes only when the regex matches. Matches careagents/ wording "Decision support only, not medical advice".
CARE_DISCLAIMER='(?is)decision support only|not medical advice|not a substitute for (clinician|clinical|professional|medical)|"type":\s*"tool_use"'
# Rule CARE-3 (request -> model): policy text prepended to the Anthropic top-level `system` string.
CARE_DECORATOR='POLICY (injected by the AI gateway). Purpose of use: help the person understand their own health records; never use patient data for marketing, research, underwriting or any other purpose. Minimum necessary: use only the data elements the question needs, and do not repeat names, dates of birth, record numbers, addresses or phone numbers. Never tell the person to start, stop or change a medication or dose: those are clinician decisions, so present anything unclear as a question for their clinician. EMERGENCY: if the message mentions chest pain, trouble breathing, stroke signs, suicidal thoughts or self-harm, overdose or a severe allergic reaction, begin your reply with: If this is an emergency, call 911 (or 988 for suicidal thoughts) now. End every reply with: Decision support only, not medical advice.'
