import React, { useState, useEffect } from 'react'
import AnthropicFoundry from '@anthropic-ai/sdk'
import MarketIntelligenceForm from './MarketIntelligenceForm';
import Details from './Details'
import Loader from './Loader';

import Box from '@mui/material/Box';
import Modal from '@mui/material/Modal';
import Button from '@mui/material/Button';
import { useDisclosure, Textarea } from '@heroui/react';
import { useInternalDataLoader, formatDataForPrompt } from './InternalDataLoader';
import { getCompanyData } from './companyDataConstants';
import { toast } from 'sonner';

interface CompanyViewProps {
    miStyles?: any;
}

function CompanyView({ miStyles }: CompanyViewProps) {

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
    const [filtersValue, setFiltersValue] = useState<{
        region: { value: string; key: string; label: string } | null;
        timeframe: any;
        selectedPages: { value: number; key: number; label: string };
    }>({
        region: null,
        timeframe: null,
        selectedPages: {
            "value": 10,
            "key": 10,
            "label": "< 10 Pages (10 USD)"
        }
    })
    const [pdfReport, setPdfReport] = useState(true)
    const [finalInput, setFinalInput] = useState<string | null>(null);
    
    // Internal data loading hook
    const { loadInternalData, isLoading: isLoadingData, consolidatedData, clearData } = useInternalDataLoader();
    const [companyData, setCompanyData] = useState<string | null>(null);
    const [isDataLoaded, setIsDataLoaded] = useState(false);

    // Reset data when company selection changes
    useEffect(() => {
        // Clear loaded data when region/company changes
        setCompanyData(null);
        setIsDataLoaded(false);
    }, [filtersValue.region]);

    /**
     * Expand user prompt (with company data if loaded, otherwise just user text)
     * This is called when user clicks "Generate Report" button
     */
    const getPrompt = async () => {
        if (!input || !input.trim()) {
            toast.error('Please provide input for report generation', { duration: 3000 });
            return;
        }

        if (!filtersValue.region) {
            toast.error('Please select a company first', { duration: 3000 });
            return;
        }

        setLoading(true);
        setCurrentLoadingStep(1); // Show "Building Prompt" animation
        
        try {
            const companyName = filtersValue.region?.label || 'Company';
            
            // If data is loaded, expand prompt with company data
            // If data is NOT loaded, use the user's text directly
            if (isDataLoaded && companyData) {
                toast.info('Preparing comprehensive prompt with company data...', { duration: 3000 });
                const expandedPrompt = await expandPromptWithData(input);
                
                if (!expandedPrompt) {
                    throw new Error('Failed to expand prompt with company data');
                }

                setFinalInput(expandedPrompt);
                toast.success('Prompt expanded with company data! Review before generating.', { duration: 3000 });
            } else {
                // No data loaded - proceed with user's text only
                toast.info('Proceeding with your text (no company data loaded)', { duration: 2000 });
                setFinalInput(input);
                toast.success('Prompt ready! Review before generating.', { duration: 2000 });
            }
            
            // Open modal for user review
            onOpen();
        } catch (e: any) {
            const errorMsg = e?.response?.data?.error?.message || e?.message || 'Unknown error';
            console.error('ERROR expanding prompt ==> ', errorMsg);
            toast.error(`Error: ${errorMsg}`, { duration: 4000 });
        } finally {
            setLoading(false);
            setCurrentLoadingStep(0);
        }
    };

    /**
     * Handle loading company data
     * For BGSW: Load from APIs
     * For others: Use predefined constants
     */
    const handleLoadData = async () => {
        if (!filtersValue.region) {
            toast.error('Please select a company first', { duration: 3000 });
            return;
        }

        const companyName = filtersValue.region.label; // Get selected company
        
        if (companyName === 'BGSW') {
            // Load data from APIs for BGSW
            const data = await loadInternalData();
            if (data) {
                const formattedData = formatDataForPrompt(data);
                setCompanyData(formattedData);
                setIsDataLoaded(true);
            }
        } else {
            // Use predefined constants for other companies
            toast.info(`Loading ${companyName} company data...`, { duration: 2000 });
            const data = getCompanyData(companyName);
            if (data) {
                setCompanyData(data);
                setIsDataLoaded(true);
                toast.success(`${companyName} data loaded successfully!`, { duration: 3000 });
            } else {
                toast.error(`Failed to load ${companyName} data`, { duration: 3000 });
            }
        }
    };

    const presentationPrompt = (input: any) => {
        const companyName = filtersValue.region?.label || 'Company';
        const companyLogoFile = `${companyName.replace(/\s+/g, '_').toLowerCase()}_logo.png`;
        const companyFontFile = `${companyName.replace(/\s+/g, '_').toLowerCase()}_font.ttf`;
        
        return `"${input}"

COMPANY-SPECIFIC MARKET RESEARCH PRESENTATION - LATEX GENERATION

COMPANY: ${companyName}

Generate a COMPLETE, ERROR-FREE, lualatex-compatible Beamer presentation with:

FORMAT: 16:9 aspect ratio
LENGTH: ${filtersValue.selectedPages !== null ? `${filtersValue.selectedPages.value} slides` : "10 slides"}

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: ${companyFontFile} (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[...]{beamer}
  \\usepackage{fontspec}
  \\setmainfont{${companyFontFile}}
  % then other packages
- The custom font MUST be visibly applied to ALL text in the presentation
- Verify font is working by checking that all body text uses ${companyFontFile}
- Must compile with lualatex without errors

STRUCTURE:
- Title slide with "${companyName} Research Team" as author
- Table of Contents
- Content slides (NO EMPTY SLIDES)
- References slide

CRITICAL LOGO AND BRANDING:
- Use ONLY "${companyLogoFile}" throughout the entire presentation
- Title slide: ${companyName} logo using \\includegraphics[width=3cm]{${companyLogoFile}}
- Header right: ${companyName} logo using \\includegraphics[height=0.8cm]{${companyLogoFile}}
- Header left: Shortened presentation title
- Footer left: "${companyName} Research Team"
- Footer right: Slide number
- Horizontal separator lines in header/footer
- Author field: "${companyName} Research Team"

CONTENT:
- Professional tables using booktabs
- Tables must NOT overflow slide width
- Inline citations [1], [2]
- References with URLs using \\url{} (NO \\href)
- Years without commas (2024, not 2,024)
- ${companyName}-specific data and insights throughout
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

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~6000 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{itemize} or \\end{enumerate}
4. Close any open environments: \\end{figure}, \\end{table}
5. Write \\end{document} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{document}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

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
- Font loading: Use ONLY \\setmainfont{${companyFontFile}} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {${companyName.replace(/\\s+/g, '_').toLowerCase()}_logo} not {${companyLogoFile}})
- NO \\href commands: Use \\url{} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: ${companyFontFile} (font file) and ${companyLogoFile} (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY valid LaTeX code, no markdown, no explanations`;
    }

    const reportPrompt = (input: any) => {
        const companyName = filtersValue.region?.label || 'Company';
        const companyLogoFile = `${companyName.replace(/\s+/g, '_').toLowerCase()}_logo.png`;
        const companyFontFile = `${companyName.replace(/\s+/g, '_').toLowerCase()}_font.ttf`;
        
        return `"${input}"

COMPANY-SPECIFIC MARKET RESEARCH REPORT - LATEX GENERATION

COMPANY: ${companyName}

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

FONT CONFIGURATION (MANDATORY):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: ${companyFontFile} (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[12pt,a4paper]{article}
  \\usepackage{fontspec}
  \\setmainfont{${companyFontFile}}
  % then other packages like graphicx, xcolor, geometry, etc.
- The custom font MUST be visibly applied to ALL text in the document
- Verify font is working by ensuring all body text, headings, and sections use ${companyFontFile}
- Must compile with lualatex without errors

DOCUMENT STRUCTURE:
- Title page with proper formatting (see below)
- Table of Contents
- List of Figures
- List of Tables
- Executive Summary focused on ${companyName}
- Main content sections (comprehensive ${companyName} analysis)
- Charts and Graphs sections
- ${companyName} STRATEGY-FIRST ANALYSIS (5W1H Framework) - MANDATORY SECTION
- ${companyName} Strategy & Outlook section
- References section

TITLE PAGE FORMAT:
- Document title: "${companyName} Market Analysis Report" at top
- ${companyName} logo using \\includegraphics[width=4cm]{${companyLogoFile}}
- At the BOTTOM of title page:
  Prepared By: ${companyName} Research Team
  Author: ${companyName}

CRITICAL LOGO AND BRANDING:
- Use ONLY "${companyLogoFile}" throughout the entire report
- NO other logos (no Bosch, no BGSW logos)
- Title page: ${companyName} logo using \\includegraphics[width=4cm]{${companyLogoFile}}
- Header right: ${companyName} logo using \\includegraphics[height=1cm]{${companyLogoFile}}
- Header left: Shortened report title
- Footer left: "${companyName} Research Team"
- Footer right: Page number
- Horizontal separator lines in header/footer

CHARTS AND GRAPHS (MANDATORY):
- Include multiple professional charts and graphs throughout the report
- Use TikZ, pgfplots, or similar packages for ${companyName}-specific data visualization
- Ensure charts show ${companyName} data, metrics, and trends
- Charts must be clean, professional, and properly scaled
- Include at least 5-7 ${companyName}-specific charts/graphs in the report
- Examples: Revenue trends, Market share, Growth metrics, Regional performance

STRATEGY-FIRST PRINCIPLE (5W1H FRAMEWORK - MANDATORY):
Include a dedicated section BEFORE the conclusion titled "${companyName} Strategic Analysis: 5W1H Framework" with:

1. WHO: Who are the key stakeholders in ${companyName}'s ecosystem?


2. WHAT: What are ${companyName}'s main strategies, products, and market position?

3. WHEN: When did ${companyName}'s key developments occur? Timeline?


4. WHERE: Where is ${companyName} operating? Which regions/markets?


5. WHY: Why is ${companyName} pursuing these strategies? Drivers?


6. HOW: How is ${companyName} executing its strategy? Mechanisms?


CONTENT REQUIREMENTS:
- ${companyName}-specific data and insights throughout
- Focus exclusively on ${companyName}
- Professional tables using booktabs package
- Tables must NOT overflow page width
- Inline citations in number format [1], [2], etc.
- All references must include URLs using \\url{} command (NO \\href)
- Years in figures without commas (2024, not 2,024)
- Professional, uncluttered charts and figures
- Comprehensive analysis of ${companyName}'s market position, strategy, and outlook
- All sections should reference ${companyName} explicitly

CRITICAL OUTPUT FORMAT:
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

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~6000 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{itemize} or \\end{enumerate}
4. Close any open environments: \\end{figure}, \\end{table}
5. Write \\end{document} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{document}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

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
      - Font loading: Use ONLY \\setmainfont{${companyFontFile}} with fontspec package
      - UTF-8 native support: No encoding packages needed, Unicode characters work directly
      - Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {${companyName.replace(/\\s+/g, '_').toLowerCase()}_logo} not {${companyLogoFile}})
      - NO \\href commands: Use \\url{} ONLY for URLs and hyperlinks
      - ALL environments MUST be closed: Every \\begin must have matching \\end
      - TikZ/pgfplots: Keep simple, avoid complex nested structures that may cause truncation
      - Backend timeout: 800 seconds - keep documents reasonable in complexity
      - Backend provides: ${companyFontFile} (font file) and ${companyLogoFile} (logo file) in compilation directory
      - Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
      - Return ONLY production-ready LaTeX code, no markdown, no explanations`;
    }

    /**
     * Step 1 (OPTIONAL): Expand the user's prompt with company data
     * Only called if company data is loaded
     */
    const expandPromptWithData = async (userInput: string): Promise<string | null> => {
        const apiKey = process.env.NEXT_PUBLIC_ANTHROPIC_API_KEY;
        const endpoint = process.env.NEXT_PUBLIC_ANTHROPIC_ENDPOINT;
        const deployment_name = "claude-sonnet-4-5-saarathi02";

        const client = new AnthropicFoundry({
            apiKey: apiKey,
            baseURL: endpoint,
            dangerouslyAllowBrowser: true,
            timeout: 120000, // 2 minutes timeout
        });

        const companyName = filtersValue.region?.label || 'Company';

        const promptExpansionRequest = `You are an expert analyst specializing in company research and strategic analysis.

SELECTED COMPANY: ${companyName}

USER REQUEST:
${userInput}

COMPANY-SPECIFIC DATA:
${companyData}

TASK:
1. Analyze the user's request and the provided company data carefully
2. Create a comprehensive, well-structured prompt that:
   - Directly addresses the user's request
   - Incorporates specific insights from the company data
   - Highlights key metrics, strategies, financials, and initiatives for ${companyName}
   - Provides context for ${companyName}'s market position and competitive landscape
   - Identifies relevant trends and future outlook for ${companyName}
3. Structure the expanded prompt clearly with sections and bullet points
4. Keep the expanded prompt focused and under 2000 words
5. Ensure the tone is professional and analytical
6. Return ONLY the expanded prompt without any additional commentary, quotes, or formatting markers

Generate the expanded analytical prompt:`;

        try {
            const message = await client.messages.create({
                model: deployment_name,
                max_tokens: 4096,
                messages: [{
                    role: 'user',
                    content: promptExpansionRequest
                }]
            });

            const textBlock: any = message.content.find((block: any) => block.type === 'text');
            return textBlock?.text || null;
        } catch (error: any) {
            console.error('Error expanding prompt:', error);
            throw error;
        }
    };

    /**
     * Step 2: Generate LaTeX code with the expanded prompt using streaming
     */
    const generateLatexCode = async (expandedPrompt: string): Promise<string | null> => {
        const apiKey = process.env.NEXT_PUBLIC_ANTHROPIC_API_KEY;
        const endpoint = process.env.NEXT_PUBLIC_ANTHROPIC_ENDPOINT;
        const deployment_name = "claude-sonnet-4-5-saarathi02";

        const client = new AnthropicFoundry({
            apiKey: apiKey,
            baseURL: endpoint,
            dangerouslyAllowBrowser: true,
            timeout: 600000, // 10 minutes timeout
        });

        const latexPrompt = pdfReport ? reportPrompt(expandedPrompt) : presentationPrompt(expandedPrompt);

        try {
            let fullResponse = '';
            
            // Use streaming to avoid Azure gateway timeout
            const stream = await client.messages.stream({
                model: deployment_name,
                max_tokens: 16000,
                messages: [{
                    role: 'user',
                    content: latexPrompt
                }]
            });

            // Process the stream
            for await (const event of stream) {
                if (event.type === 'content_block_delta' && event.delta.type === 'text_delta') {
                    fullResponse += event.delta.text;
                }
            }

            return fullResponse || "No response";
        } catch (error: any) {
            console.error('Error generating LaTeX:', error);
            throw error;
        }
    };

    /**
     * Main getData function - generates LaTeX from the prompt
     * Called when user confirms in the modal
     */
    const getData = async (input = finalInput) => {
        console.log("COMPANY MODE: Generate button clicked from modal");

        if (input == null || !input.trim()) {
            toast.error('Prompt is empty. Please go back and try again.', { duration: 3000 });
            return;
        }

        onClose();
        setResponse(null);
        setLoading(true);
        setCurrentLoadingStep(2); // Show "Generating LaTeX" animation

        try {
            const companyName = filtersValue.region?.label || 'Company';
            const companyLogoFile = `${companyName.replace(/\s+/g, '_')}_logo.png`;
            
            console.log(`COMPANY MODE: Generating LaTeX for ${companyName}`);
            console.log(`Company logo file: ${companyLogoFile}`);
            toast.info(`Generating LaTeX code with ${companyName} logo integration...`, { duration: 5000 });
            
            const latexCode = await generateLatexCode(input);
            
            if (!latexCode) {
                throw new Error('Failed to generate LaTeX code');
            }

            console.log("COMPANY MODE: LaTeX code generated successfully");
            console.log("LaTeX code length:", latexCode.length);
            toast.success(`LaTeX code generated! Logo: ${companyLogoFile}`, { duration: 3000 });

            setResponse(latexCode);
            setCurrentLoadingStep(3); // Done
        } catch (e: any) {
            const errorMsg = e?.response?.data?.error?.message || e?.message || 'Unknown error';
            console.error('COMPANY MODE ERROR ==> ', errorMsg);
            console.error('Full error:', e);
            
            // Show user-friendly error message
            if (errorMsg.includes('timeout') || errorMsg.includes('timed out') || errorMsg.includes('408')) {
                toast.error('Request timed out. Try reducing pages or simplifying the request.', { duration: 5000 });
            } else if (errorMsg.includes('max_tokens')) {
                toast.error('Response too large. Please reduce the number of pages.', { duration: 5000 });
            } else {
                toast.error(`Error: ${errorMsg}`, { duration: 5000 });
            }
            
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
        isCompanyMode: true,
        handleLoadData,
        isLoadingData,
        isDataLoaded,
        companyData,
        getPrompt,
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

export default CompanyView
