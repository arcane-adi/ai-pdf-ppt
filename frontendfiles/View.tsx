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
import { toast } from 'sonner';

interface ViewProps {
    isCompanyMode: boolean;
}

function View({ isCompanyMode }: ViewProps) {

    const style = {
        position: 'absolute',
        top: '50%',
        left: '50%',
        transform: 'translate(-50%, -50%)',
        // Responsive width: 90% on mobile, 70% on tablet, 600px max on desktop
        width: {
            xs: '90%',  // extra-small screens
            sm: '70%',  // small screens
            md: 600,    // medium screens and up
        },
        maxHeight: '90vh', // Prevent the modal from being taller than the screen
        overflowY: 'auto', // Add scroll if content is too long
        bgcolor: 'background.paper',
        //   border: '2px solid #000',Loader_wrapper

        boxShadow: "-1px 1px 32px #e57fbe87",
        p: {
            xs: 2, // smaller padding on mobile
            md: 4  // larger padding on desktop
        },
    };

    const { isOpen, onOpen, onOpenChange, onClose } = useDisclosure();
    const [input, setInput] = useState<string | null>(null);
    const [response, setResponse] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [currentLoadingStep, setCurrentLoadingStep] = useState(0);
    const [filtersValue, setFiltersValue] = useState({
        region: isCompanyMode ? null : [],
        timeframe: null,
        selectedPages: {
            "value": 10,
            "key": 10,
            "label": "< 10 Pages (10 USD)"
        }
    })
    const [pdfReport, setPdfReport] = useState(true)
    const [finalInput, setFinalInput] = useState<string | null>(null);

    // 4. For the bosch logo all across the title page, headers and footers, use the file name as "bosch_logo.png". 

    const presentationPrompt = (input: any) => `"${input}"
${isCompanyMode ? 'Note: This is a Company-specific analysis request.' : ''}
1. Come up with a lualatex based code to generate a 16:9 format presentation for the above request ${filtersValue.selectedPages !== null ? `which will produce a ${filtersValue.selectedPages.value}-page presentation` : ""}
2. FONT CONFIGURATION (MANDATORY - CRITICAL): Use fontspec package AFTER documentclass but BEFORE other packages. Font file: bgsw_font.ttf. EXACT SYNTAX: \\documentclass[...]{beamer} then \\usepackage{fontspec} then \\setmainfont{bgsw_font.ttf} then other packages. The font MUST be visibly applied to ALL text. Backend provides font file. Must compile with lualatex.
3. Make sure there are no empty slides at all, especially those ones with the figures/pictures
4. In the title page, add the author as "BGSW Market Research Team (BGSW/BDO)" and also have Bosch logo  (bosch-logo.png). 
5. Get the inline citations in number format and the references(have urls also in the references) done properly by hyperlinking them. 
6. Have tables and figures all along.
7. The figures should be professional with no clutter and the years in the pictures should not be separated by any commas. 
8. Make sure that the tables are not overflowing the page horizontally. 
9. Get the header and footer also done. 
10. The right side of the header should be Bosch logo and the left side should be the shortened title of the presentation.
11. The right side of the footer should be the page number and the left should be "BGSW/BDO". 
12. Also, have line separators in both the header and footer. 
13. STRICT LUALATEX COMPILATION: Code MUST compile with lualatex without ANY errors. Use ONLY lualatex-compatible packages (fontspec, graphicx, xcolor, booktabs, etc.). DO NOT use inputenc or fontenc. Font loading via fontspec only. No compilation errors or warnings allowed.
14. DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY): The ABSOLUTE LAST LINE of your output MUST be \\end{document}. NO text, NO characters, NO comments after \\end{document}. NO truncated content, NO mid-sentence endings, NO incomplete \\item entries. ALL environments MUST be properly closed (\\begin matched with \\end). ALL braces MUST be balanced. If approaching output limit, IMMEDIATELY start concluding sections. Better to have a shorter COMPLETE document than a longer INCOMPLETE one. Reserve final 100 tokens for proper document closure.
15. LENGTH MANAGEMENT (CRITICAL): Monitor your output length constantly. If approaching limits, reduce detail in remaining sections. Prioritize document completion over comprehensive detail. Cut sections short if needed but ALWAYS close properly. Do NOT start new sections if insufficient space to complete them.
16. FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST): (1) Does document end with \\end{document}? (2) Are all \\begin{...} environments closed with \\end{...}? (3) Are all sentences complete (no trailing commas or mid-word cutoffs)? (4) Are all lists properly closed? (5) Is there nothing after \\end{document}? If ANY answer is NO, FIX IT before responding.
17. Ensure the Table of Contents, and References sections are present with the relevant details. 
18. Strictly Follow the suggestions that I have given above for all the aspects of the presentation.`

// 3. For the bosch logo all across the title page, headers and footers, use the file name as "bosch_logo.png". 
    const reportPrompt = (input: any) => `"${input}"
${isCompanyMode ? 'Note: This is a Company-specific analysis request.' : ''}
1. Come up with a lualatex based code for the above request ${filtersValue.selectedPages !== null ? `which will produce a ${filtersValue.selectedPages.value}-page report` : ""}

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

TASK:
Generate a COMPLETE, professional market research report using LaTeX.

LENGTH:
${filtersValue.selectedPages !== null 
  ? `- Approximately ${filtersValue.selectedPages.value} pages.` 
  : ""} 
Produce a complete lualatex-compatible LaTeX report with the following mandatory structure and rules:

🚨 ABSOLUTE LENGTH LIMITS (NON-NEGOTIABLE):
- Maximum output: 16000 tokens (YOU WILL BE CUT OFF if you exceed this)
- Target: 12-15 pages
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

DOCUMENT STRUCTURE:
- Title page
- Table of Contents
- List of Figures
- List of Tables
- Main content sections
- References section

TITLE PAGE:
- Author: “BGSW Market Research Team (BGSW/BDO)”
- Show Bosch logo via file name bosch_logo.png


HEADERS & FOOTERS:
- Header left: shortened report title
- Header right: Bosch logo (bosch_logo.png)
- Footer left: BGSW/BDO
- Footer right: page number
- Both header & footer include horizontal separator lines

TABLES:
- Use booktabs
- No page-width overflow
- Must compile with lualatex

FIGURES & CHARTS:
- Backend-generated, NOT LaTeX images
- No \includegraphics for charts
- No TikZ/pgfplots/external images
- After each related table insert EXACT placeholder (own lines):
START PLACEHOLDER
Chart Type: bar
Title: <short descriptive chart title>
END PLACEHOLDER
- One placeholder per chart, always after tables
- Professional, uncluttered
- Years like 2023 (no commas)

CITATIONS & REFERENCES:
- Numeric inline [1]
- All references include URLs wrapped in \\url\{\}
- No \href

STRATEGY-FIRST (5W1H) SECTION BEFORE CONCLUSION:
Answer WHO, WHAT, WHEN, WHERE, WHY, HOW

OUTCOMES & IMPLICATIONS SECTION:
- Expected outcomes
- Strategic implications
- Actionable recommendations
- Future outlook

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{document}
- NO text, NO characters, NO comments after \\end{document}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every { has matching })
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 100 tokens for proper document closure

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
- Reserve AT LEAST 200 tokens for document closure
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
⚠️ NEVER write \\subsection or \\section without completing it - if unsure, DON'T START IT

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
- TikZ/pgfplots: Keep simple, avoid complex nested structures that may cause truncation
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: bgsw_font.ttf (font file) and bosch_logo.png (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY production-ready LaTeX code, no markdown, no explanations

STRICT:
If cannot guarantee lualatex compilation, output nothing.
Return only LaTeX code, no explanations, no markdown.`

    const getData = async (input = finalInput) => {
        console.log("generate button clicked !");

        if (input == null) return
        onClose()
        setResponse(null)
        setLoading(true);
        setCurrentLoadingStep(1);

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
            console.log("Generating LaTeX code with streaming...");
            toast.info('Generating LaTeX code (streaming response)...', { duration: 5000 });
            setCurrentLoadingStep(2);
            
            let fullResponse = '';
            
            // Use streaming to avoid Azure gateway timeout
            const stream = await client.messages.stream({
                model: deployment_name,
                max_tokens: 16000,
                messages: [{
                    role: 'user',
                    content: pdfReport ? reportPrompt(input) : presentationPrompt(input)
                }]
            });

            // Process the stream
            for await (const event of stream) {
                if (event.type === 'content_block_delta' && event.delta.type === 'text_delta') {
                    fullResponse += event.delta.text;
                }
            }

            const assistantResponse = fullResponse || "No response";

            console.log("LaTeX code generated successfully");
            console.log("LaTeX code length:", assistantResponse.length);
            toast.success('LaTeX code generated successfully!', { duration: 3000 });

            setResponse(assistantResponse)
            setCurrentLoadingStep(3)
        } catch (e: any) {
            const errorMsg = e?.response?.data?.error?.message || e?.message || 'Unknown error';
            console.error('ERROR ==> ', errorMsg);
            console.error('Full error:', e);
            
            // Show user-friendly error message
            if (errorMsg.includes('timeout') || errorMsg.includes('timed out') || errorMsg.includes('408')) {
                toast.error('Request timed out. Try reducing pages or simplifying the request.', { duration: 5000 });
            } else if (errorMsg.includes('max_tokens')) {
                toast.error('Response too large. Please reduce the number of pages.', { duration: 5000 });
            } else {
                toast.error(`Error: ${errorMsg}`, { duration: 5000 });
            }
            
            setCurrentLoadingStep(0)
        }
        setLoading(false);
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
        isCompanyMode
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


            {/* <Modal size='3xl' isOpen={isOpen} onOpenChange={onOpenChange}>
                <ModalContent>
                    {(onClose) => (
                        <>
                            <ModalHeader className="flex flex-col gap-1 text-default-400">Confirm Your Request?</ModalHeader>
                            <ModalBody className='bg-default-100 border-1 border-gray-200 p-5'>
                                <Textarea
                                    labelPlacement='outside-top'
                                    label="Generated Query"
                                    description="This query was generated by AI based on your input. Feel free to review and modify it before moving forward."
                                    variant='bordered'
                                    classNames={{
                                        inputWrapper: 'bg-white',
                                        input: 'text-xl font-light italic py-3'
                                    }}
                                    value={finalInput??''}
                                    onChange={(e) => setFinalInput(e.target.value)}
                                />
                            </ModalBody>
                            <ModalFooter className='justify-center'>
                             
                                <button color="secondary" size='lg' onPress={() => getData()} style={{background:"red"}}>
                                    Generate  {pdfReport ? 'Report' : 'Presentation'}
                                </button>
                            </ModalFooter>
                        </>
                    )}
                </ModalContent>
            </Modal> */}
        </>
    )
}

export default View