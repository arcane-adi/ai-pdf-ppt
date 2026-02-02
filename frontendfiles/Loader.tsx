import CustomCard from './Card'
import { Bot, CheckCircle, Search, Zap,Settings,Combine,Lightbulb,Puzzle,LayoutGrid,Hourglass,Sparkles } from 'lucide-react';
import React from 'react'
import { Progress } from "@heroui/react";
import CircularProgress from '@mui/material/CircularProgress';

function Loader({ currentStep }) {
    const steps = [
        { icon: Settings, label: "Request Setup", duration: 1000 },
        { icon: LayoutGrid, label: "Data Aggregation and Analysis", duration: 1000 },
        { icon: Lightbulb, label: "Extracting Intelligence", duration: 1000 },
        { icon: Puzzle, label: "Report Synthesis", duration: 500 }
    ];

    return (
        <div className='fixed top-0 left-0 z-50 backdrop-blur-xs bg-black/20 size-full flex justify-center items-center transition-all  loader_cover' >
             <div className='Loader_wrapper'>
                 
                    <div className='loader_head'>
                        <div className='loader_header_right'>
                           <Sparkles  /> <span className="font-medium">  Generating Insights</span>
                        </div>
                        <div className='loader_header-left'>
                            <CircularProgress variant="determinate" value={currentStep * 25} color='red'/>
                            <span className="text-muted-foreground">{currentStep * 25}%</span>
                        </div>
                        
                       
                    </div>
                    <div className='loader_inner'>
                          
                             
                                <div className="loader_progress">
                    {steps.map((step, index) => {
                        const StepIcon = step.icon;
                        const isActive = index === currentStep;
                        const isCompleted = index < currentStep;

                        return (
                            <div
                                key={index}
                                className={`MI_loader_tabs  ${isActive
                                    ? "  MI_current_step"
                                    : isCompleted
                                        ? "  MI_completed_step"
                                        : "  MI_upcoming_step"
                                    }`}
                            >
                                <div
                                    className={`w-8 h-8 rounded-full flex items-center justify-center ${isActive
                                        ? "bg-blue-500 text-white animate-spin"
                                        : isCompleted
                                            ? "bg-green-500 text-white"
                                            : "bg-slate-300 dark:bg-slate-600 text-slate-600 dark:text-slate-300"
                                        }`}
                                >
                                    <StepIcon className="w-4 h-4" />
                                </div>
                                <span
                                    className={`me-20 font-medium ${isActive
                                        ? "text-blue-900 dark:text-blue-100"
                                        : isCompleted
                                            ? "text-green-900 dark:text-green-100"
                                            : "text-muted-foreground"
                                        }`}
                                >
                                    {step.label}
                                </span>
                                {/* {isActive && (
                                    <div className="ml-auto">
                                        <div className="flex space-x-1">
                                            <div className="w-2 h-2 bg-blue-500 rounded-full animate-blink"></div>
                                            <div className="w-2 h-2 bg-blue-500 rounded-full animate-blink" style={{ animationDelay: "0.1s" }}></div>
                                            <div className="w-2 h-2 bg-blue-500 rounded-full animate-blink" style={{ animationDelay: "0.2s" }}></div>
                                        </div>
                                    </div>
                                )}
                                {isCompleted && (
                                    <CheckCircle className="w-5 h-5 text-green-500 ml-auto" />
                                )} */}
                            </div>
                        );
                    })}
                </div>
                          
                    </div>
                  

                    {/* <Progress color='danger' aria-label="Loading..." className="max-w-md" value={currentStep * 25} /> */}
{/* <LinearProgress value={currentStep * 25}  /> */}
                    {/* <Progress value={progress} className="h-3" /> */}
               

                
            </div>
        </div>
    )
}

export default Loader