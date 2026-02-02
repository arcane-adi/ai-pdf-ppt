import React, { useState } from 'react'
import axios from 'axios'
import AnthropicFoundry from '@anthropic-ai/sdk'
import MarketIntelligenceForm from './MarketIntelligenceForm';
import Details from './Details'
import Loader from './Loader';

import Box from '@mui/material/Box';
import Modal from '@mui/material/Modal';
import Button from '@mui/material/Button';
import { useDisclosure, Textarea } from '@heroui/react';

interface GenericViewProps {
    miStyles?: any;
}

function GenericView({ miStyles }: GenericViewProps) {

    const style = {
        position: 'absolute',
        top: '50%',
        left: '50%',
        transform: 'translate(-50%, -50%)',
        width: {
            xs: '90%',
            sm: '70%',
            md: 600,
        },
        maxHeight: '90vh',
        overflowY: 'auto',
        bgcolor: 'background.paper',
        boxShadow: "-1px 1px 32px #e57fbe87",
        p: {
            xs: 2,
            md: 4
        },
    };

    const { isOpen, onOpen, onOpenChange, onClose } = useDisclosure();
    const [input, setInput] = useState<string | null>(null);
    const [response, setResponse] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [currentLoadingStep, setCurrentLoadingStep] = useState(0);
    const [filtersValue, setFiltersValue] = useState({
        region: [],
        timeframe: null,
        selectedPages: {
            "value": 10,
            "key": 10,
            "label": "< 10 Pages (10 USD)"
        }
    })
    const [pdfReport, setPdfReport] = useState(true)
    const [finalInput, setFinalInput] = useState<string | null>(null);

    const presentationPrompt = (input: any) => `"${input}"

GENERIC MARKET RESEARCH PRESENTATION - LATEX GENERATION

Generate a COMPLETE, ERROR-FREE, lualatex-compatible Beamer presentation with:

FORMAT: 16:9 aspect ratio
LENGTH: ${filtersValue.selectedPages !== null ? `${filtersValue.selectedPages.value} slides` : "10 slides"}

STRUCTURE:
- Title slide with "BGSW Market Research Team (BGSW/BDO)" as author
- Table of Contents
- Content slides (NO EMPTY SLIDES)
- References slide

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: bgsw_font.ttf (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[...]{beamer}
  \\usepackage{fontspec}
  \\setmainfont{bgsw_font.ttf}
  % then other packages
- The custom font MUST be visibly applied to ALL text in the presentation
- Verify font is working by checking that all body text uses bgsw_font.ttf
- Must compile with lualatex without errors

LOGO USAGE:
- Use ONLY "bosch_logo.png" for ALL Bosch logos
- Header right: Bosch logo (bosch_logo.png)
- Header left: Shortened presentation title
- Footer left: "BGSW/BDO"
- Footer right: Slide number
- Include horizontal separator lines

CONTENT:
- Professional tables using booktabs
- Tables must NOT overflow slide width
- Inline citations [1], [2]
- References with URLs using \\url{}
- No \\href command
- Years without commas (2024, not 2,024)
- Clean, professional figures

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{document}
- NO text, NO characters, NO comments after \\end{document}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every { has matching })
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 200 tokens minimum for proper document closure

LENGTH MANAGEMENT (CRITICAL - PROACTIVE TRUNCATION REQUIRED):
- You MUST monitor your output length at ALL times
- When you reach approximately 70-80% of your expected output capacity, IMMEDIATELY begin concluding
- DO NOT start new sections, subsections, figures, tables, or tikz graphics if you cannot complete them
- If you are in the middle of a section when approaching limits:
  * Complete the current sentence
  * Close all open environments (\\end{itemize}, \\end{enumerate}, \\end{section}, etc.)
  * Skip remaining sections entirely
  * Go directly to \\end{document}
- NEVER start a \\begin{figure}, \\begin{tikzpicture}, \\begin{table}, or \\begin{itemize} unless you have space to complete it
- It is BETTER to have a 5-page COMPLETE document than a 10-page INCOMPLETE document

EARLY TERMINATION PROTOCOL (MANDATORY at 75% = 3750 tokens):
🚨 WHEN YOU REACH ~3750 TOKENS:
1. STOP starting any new section, subsection, figure, table, or list
2. Complete ONLY the current sentence or paragraph
3. Close ALL open environments immediately:
   - \end{itemize}, \end{enumerate}
   - \end{figure}, \end{table}
   - \end{section}
4. Write \end{document} on a new line
5. STOP - do not write ANYTHING after \end{document}

🚨 CRITICAL: NO TikZ/pgfplots - these consume too many tokens and cause truncation
⚠️ NEVER write \subsection or \section without completing it - if unsure, DON'T START IT

FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST):
1. Does document end with \\end{document}? 
2. Are all \\begin{...} environments closed with \\end{...}?
3. Are all sentences complete (no trailing commas or mid-word cutoffs)?
4. Are all lists properly closed?
5. Are all figures/tables/tikzpictures properly closed?
6. Is there nothing after \\end{document}?
If ANY answer is NO, DELETE incomplete content and close properly

STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{bgsw_font.ttf} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {bosch_logo} not {bosch_logo.png})
- NO \\href commands: Use \\url{} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: bgsw_font.ttf (font file) and bosch_logo.png (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY valid LaTeX code, no markdown, no explanations`

    const reportPrompt = (input: any) => `"${input}"

GENERIC MARKET RESEARCH REPORT - LATEX GENERATION

🚨 ABSOLUTE LENGTH LIMITS (NON-NEGOTIABLE):
- Maximum output: 16000 tokens (YOU WILL BE CUT OFF if you exceed this)
- Target: ${filtersValue.selectedPages !== null ? `${filtersValue.selectedPages.value} pages` : "12-15 pages"}
- MAXIMUM 8 SECTIONS (Introduction + 6 content sections + Conclusion)
- 🚫 ABSOLUTELY NO TikZ, pgfplots, or \begin{tikzpicture} - FORBIDDEN - causes truncation
- 🚫 ABSOLUTELY NO \begin{axis} or \addplot commands - use TABLES only
- Charts: Use table data ONLY - backend will generate PNG charts from tables
- When you reach 12000 tokens (~75%), IMMEDIATELY begin conclusion
- MANDATORY: Reserve final 500 tokens for proper closure with \end{document}

⚠️ TOKEN MONITORING CHECKPOINTS:
- At ~6400 tokens (40%): Should be finishing Sections 2-3
- At ~9600 tokens (60%): Should be in Sections 4-5
- At ~12000 tokens (75%): MANDATORY - Start conclusion section NOW
- Better a COMPLETE 12-page document than INCOMPLETE 15-page document

Generate a COMPLETE, ERROR-FREE, lualatex-compatible LaTeX report with:

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: bgsw_font.ttf (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[12pt,a4paper]{article}
  \\usepackage{fontspec}
  \\setmainfont{bgsw_font.ttf}
  % then other packages like graphicx, xcolor, geometry, etc.
- The custom font MUST be visibly applied to ALL text in the document
- Verify font is working by ensuring all body text, headings, and sections use bgsw_font.ttf
- Must compile with lualatex without errors

DOCUMENT STRUCTURE:
- Title page with proper formatting (see below)
- Table of Contents
- List of Figures
- List of Tables
- Executive Summary
- Main content sections (comprehensive analysis)
- Charts and Graphs sections
- STRATEGY-FIRST ANALYSIS (5W1H Framework) - MANDATORY SECTION
- References section

TITLE PAGE FORMAT:
- Document title at top
- Bosch logo using \\includegraphics[width=4cm]{bosch_logo.png}
- At the BOTTOM of title page:
  Prepared By: BGSW Market Research Team
  Author: BGSW/BDO

LOGO USAGE:
- Use ONLY "bosch_logo.png" for ALL Bosch logos (title page, headers, footers)
- Header right: Bosch logo (bosch_logo.png)
- Header left: Shortened report title
- Footer left: "BGSW/BDO"
- Footer right: Page number
- Include horizontal separator lines in both header and footer

CHARTS AND GRAPHS (MANDATORY):
- Include multiple professional charts and graphs throughout the report
- Use TikZ, pgfplots, or similar packages for data visualization
- Ensure charts are relevant to the content and properly labeled
- Charts must be clean, professional, and properly scaled
- Include at least 3-5 charts/graphs in the report

STRATEGY-FIRST PRINCIPLE (5W1H FRAMEWORK - MANDATORY):
Include a dedicated section BEFORE the conclusion titled "Strategic Analysis: 5W1H Framework" with:

1. WHO: Who are the key stakeholders, players, and affected parties?

2. WHAT: What are the main findings, trends, and market dynamics?

3. WHEN: When did these developments occur? What is the timeline?

4. WHERE: Where are these trends happening? Which regions/markets?

5. WHY: Why are these changes occurring? What are the drivers?

6. HOW: How are organizations/markets responding? What are the mechanisms?
 

CONTENT REQUIREMENTS:
- Professional tables using booktabs package
- Tables must NOT overflow page width
- Include inline citations in number format [1], [2], etc.
- All references must include URLs using \\url{} command
- No \\href command usage
- Years in figures without commas (e.g., 2024, not 2,024)
- Professional, uncluttered charts and figures

CRITICAL OUTPUT FORMAT:
STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{bgsw_font.ttf} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {bosch_logo} not {bosch_logo.png})
- NO \\href commands: Use \\url{} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- TikZ/pgfplots: Keep simple, avoid complex nested structures that may cause truncation
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: bgsw_font.ttf (font file) and bosch_logo.png (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY production-ready LaTeX code, no markdown, no explanations`

    const getData = async (input = finalInput) => {
        console.log("GENERIC MODE: Generate button clicked");

        if (input == null || !input.trim()) return;
        onClose();
        setResponse(null);
        setLoading(true);
        setCurrentLoadingStep(1); // Show "Building Prompt" animation
        
        const apiKey = process.env.NEXT_PUBLIC_ANTHROPIC_API_KEY;
        const endpoint = process.env.NEXT_PUBLIC_ANTHROPIC_ENDPOINT;
        const deployment_name = "claude-sonnet-4-5-saarathi02";

        const client = new AnthropicFoundry({
            apiKey: apiKey,
            baseURL: endpoint,
            dangerouslyAllowBrowser: true,
            timeout: 600000, // 10 minutes timeout
        });

        try {
            // Step 1: Generate LaTeX code with system prompt for Generic mode
            console.log("GENERIC MODE: Generating LaTeX code...");
            setCurrentLoadingStep(2); // Show "Generating LaTeX" animation
            
            const stream = await client.messages.stream({
                model: deployment_name,
                max_tokens: 16000,
                messages: [{
                    role: 'user',
                    content: pdfReport ? reportPrompt(input) : presentationPrompt(input)
                }]
            });

            let fullResponse = '';
            for await (const event of stream) {
                if (event.type === 'content_block_delta' && event.delta.type === 'text_delta') {
                    fullResponse += event.delta.text;
                }
            }

            const assistantResponse = fullResponse || "No response";
            console.log("GENERIC MODE: LaTeX code generated, length:", assistantResponse.length);

            setResponse(assistantResponse);
            setCurrentLoadingStep(3); // Done
        } catch (e: any) {
            const errorMsg = e?.response?.data?.error?.message || e?.message || 'Unknown error';
            console.error('GENERIC MODE ERROR ==> ', errorMsg);
            setCurrentLoadingStep(0);
        } finally {
            setLoading(false);
        }
    };


    const [modalLoader, setModalLoader] = useState(false)

    const commonProps: any = {
        setResponse,
        input: input as string,
        setInput,
        response,
        getData,
        loading,
        setCurrentLoadingStep,
        filtersValue,
        setFiltersValue,
        onOpen,
        setFinalInput,
        finalInput,
        pdfReport,
        setPdfReport, 
        modalLoader, 
        setModalLoader,
        isCompanyMode: false,
        miStyles
    }




    return (
        <>
            {
                response == null ?
                    <MarketIntelligenceForm {...commonProps} /> :
                    <Details {...commonProps} />
            }

            {
                currentLoadingStep !== 0 &&
                <Loader currentStep={currentLoadingStep} />
            }


            <div className='MI_custom_modal'>
                <Modal
                    open={isOpen}
                    onClose={onOpenChange}
                    aria-labelledby="modal-modal-title"
                    aria-describedby="modal-modal-description"
                    className='custom_modal'
                >
                    <Box sx={style}>
                        <div className='custom_modal_content'>
                            <h3>Confirm Your Request?</h3>
                            <div className='custom_modal_textarea'>
                                <Textarea
                                    labelPlacement='outside-top'
                                    label="Generated Query"
                                    description="This query was generated by AI based on your input. Feel free to review and modify it before moving forward."
                                    variant='bordered'
                                    classNames={{
                                        inputWrapper: 'bg-white',
                                        input: 'text-xl font-light italic py-3'
                                    }}
                                    value={finalInput ?? ''}
                                    onChange={(e) => setFinalInput(e.target.value)}
                                />
                            </div>
                        </div>
                        <div className='custom_modal_footer'>
                            <button onClick={() => getData()}  >
                                Generate  {pdfReport ? 'Report' : 'Presentation'}
                            </button>
                            <Button onClick={onClose} style={{ background: "#7f7c81" }}  >
                                Close
                            </Button>
                        </div>
                    </Box>
                </Modal>
            </div>
        </>
    )
}

export default GenericView
