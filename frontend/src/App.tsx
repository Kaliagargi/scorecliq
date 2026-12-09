import React from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { ScoreClickProvider } from './context/ScoreClickContext'
import { BatchesHomeScreen } from './screens/BatchesHomeScreen'
import { ExamSetupScreen } from './screens/ExamSetupScreen'
import { ScriptIntakeScreen } from './screens/ScriptIntakeScreen'
import { ReviewQueueScreen } from './screens/ReviewQueueScreen'
import { QuestionEvalScreen } from './screens/QuestionEvalScreen'
import { ScriptSummaryScreen } from './screens/ScriptSummaryScreen'
import { FeedbackReviewScreen } from './screens/FeedbackReviewScreen'
import { ReleaseReadinessScreen } from './screens/ReleaseReadinessScreen'
import { StudentReportScreen } from './screens/StudentReportScreen'
import { TutorReportsIndexScreen } from './screens/TutorReportsIndexScreen'

export const App: React.FC = () => (
  <ScoreClickProvider>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Navigate to="/batches" replace />} />
        {/* 01 · Batches home */}
        <Route path="/batches" element={<BatchesHomeScreen />} />
        {/* 02 · Exam setup & rubric approval */}
        <Route path="/exams/new" element={<ExamSetupScreen />} />
        <Route path="/exams/:examId/setup" element={<ExamSetupScreen />} />
        {/* 03 · Script intake & processing */}
        <Route path="/exams/:examId/intake" element={<ScriptIntakeScreen />} />
        <Route path="/batches/:batchId/intake" element={<ScriptIntakeScreen />} />
        {/* 04 · Batch review queue */}
        <Route path="/batches/:batchId/queue" element={<ReviewQueueScreen />} />
        {/* 05 · Question evaluation */}
        <Route path="/batches/:batchId/scripts/:scriptId/questions/:questionId" element={<QuestionEvalScreen />} />
        {/* 06 · Script summary & score approval */}
        <Route path="/batches/:batchId/scripts/:scriptId/summary" element={<ScriptSummaryScreen />} />
        {/* 07 · Feedback review */}
        <Route path="/batches/:batchId/scripts/:scriptId/feedback" element={<FeedbackReviewScreen />} />
        {/* 08 · Release readiness & delivery */}
        <Route path="/batches/:batchId/releases" element={<ReleaseReadinessScreen />} />
        <Route path="/batches/:batchId/releases/:releaseId" element={<ReleaseReadinessScreen />} />
        {/* 09 · Student report (isolated StudentShell) */}
        <Route path="/releases/:releaseId/reports/:reportId" element={<StudentReportScreen />} />
        {/* R · Tutor report index */}
        <Route path="/reports" element={<TutorReportsIndexScreen />} />
        <Route path="*" element={<Navigate to="/batches" replace />} />
      </Routes>
    </BrowserRouter>
  </ScoreClickProvider>
)

export default App
