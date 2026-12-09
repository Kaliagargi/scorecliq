import {
  BatchRecord,
  BookExcerpt,
  ExamRecord,
  QuestionEvalRecord,
  QuestionSpec,
  ReleaseReceiptRecord,
  ReviewItemRecord,
  ScriptFeedbackItem,
  ScriptRecord,
  StudentReportSnapshot,
} from '../types/scoreclick'

export const PILOT_BOOKS: Record<string, BookExcerpt[]> = {
  'NCERT-2025': [
    {
      edition: 'NCERT-2025',
      chapter: 'Chapter 2 · Acids, Bases and Salts',
      section: '2.3.1 Bleaching Powder & Water of Crystallisation',
      printedPage: 42,
      pdfPage: 49,
      excerpt:
        'Bleaching powder is produced by the action of chlorine on dry slaked lime: Ca(OH)2 + Cl2 -> CaOCl2 + H2O. Always balance water as a by-product.',
    },
    {
      edition: 'NCERT-2025',
      chapter: 'Chapter 8 · How Do Organisms Reproduce',
      section: '8.2.5 Vegetative Propagation vs Budding',
      printedPage: 131,
      pdfPage: 138,
      excerpt:
        'Hydra uses regenerative cells for reproduction by budding, whereas Bryophyllum reproduces by vegetative propagation via buds in notches along the leaf margin.',
    },
    {
      edition: 'NCERT-2025',
      chapter: 'Chapter 11 · The Human Eye and the Colourful World',
      section: '11.2.2 Hypermetropia Correction',
      printedPage: 190,
      pdfPage: 197,
      excerpt:
        'Hypermetropia (far-sightedness) arises because the focal length of the eye lens is too long or the eyeball has become too small. It is corrected using a convex (converging) lens of appropriate power.',
    },
    {
      edition: 'NCERT-2025',
      chapter: 'Chapter 12 · Electricity',
      section: '12.4 Ohm Law and Potential Difference',
      printedPage: 204,
      pdfPage: 211,
      excerpt:
        'The potential difference V across the ends of a given metallic wire in an electric circuit is directly proportional to the current I flowing through it, provided its temperature remains the same (V = IR). Always quote SI units (V, A, ohm).',
    },
    {
      edition: 'NCERT-2025',
      chapter: 'Chapter 6 · Life Processes',
      section: '6.4 Excretion and Nephron Structure',
      printedPage: 110,
      pdfPage: 117,
      excerpt:
        'Each kidney contains large numbers of filtration units called nephrons packed close together. Key labels: Bowman capsule, glomerulus, tubular part, and collecting duct.',
    },
  ],
}

export const PILOT_QUESTIONS: QuestionSpec[] = [
  {
    questionId: 'Q4',
    numberLabel: 'Q4',
    section: 'Section C · Physics',
    questionType: 'numerical',
    prompt: 'A circuit draws 0.5 A current through a 12 ohm resistor. Calculate the potential difference across its ends with formula and SI unit.',
    maxHalfMarks: 4,
    paperPage: 1,
    keyPage: 1,
    expectedAnswer: 'V = I * R = 0.5 A * 12 ohm = 6 V',
    criteria: [
      {
        criterionId: 'Q4.C1',
        questionId: 'Q4',
        description: 'States Ohm law formula V = I * R',
        maxHalfMarks: 1,
        acceptedEquivalents: ['V = IR', 'V = I x R'],
      },
      {
        criterionId: 'Q4.C2',
        questionId: 'Q4',
        description: 'Substitutes values and computes numerical result 6',
        maxHalfMarks: 2,
        acceptedEquivalents: ['0.5 * 12 = 6'],
      },
      {
        criterionId: 'Q4.C3',
        questionId: 'Q4',
        description: 'Writes correct SI unit (V or volt)',
        maxHalfMarks: 1,
        requiresUnit: true,
        acceptedEquivalents: ['V', 'volt', 'volts'],
      },
    ],
  },
  {
    questionId: 'Q8',
    numberLabel: 'Q8',
    section: 'Section A · Biology',
    questionType: 'mcq',
    prompt: 'Assertion (A): Reflex arcs have evolved in animals for quick response. Reason (R): Thinking process of the brain is fast enough without spinal cord.',
    maxHalfMarks: 2,
    paperPage: 1,
    keyPage: 1,
    expectedAnswer: 'Option (C) A is true but R is false',
    criteria: [
      {
        criterionId: 'Q8.C1',
        questionId: 'Q8',
        description: 'Selects Option (C): A is true, R is false',
        maxHalfMarks: 2,
        acceptedEquivalents: ['C', '(C)', 'Option C'],
      },
    ],
  },
  {
    questionId: 'Q9',
    numberLabel: 'Q9',
    section: 'Section A · Biology',
    questionType: 'diagram',
    prompt: 'Draw a neat labelled diagram of L.S. of a bisexual flower marking stigma, anther, style, and ovary.',
    maxHalfMarks: 4,
    paperPage: 2,
    keyPage: 1,
    expectedAnswer: 'Correct L.S. diagram with all four reproductive labels.',
    criteria: [
      {
        criterionId: 'Q9.C1',
        questionId: 'Q9',
        description: 'Accurate L.S. diagram structure of flower',
        maxHalfMarks: 2,
        acceptedEquivalents: ['L.S. flower outline with carpel and stamen'],
      },
      {
        criterionId: 'Q9.C2',
        questionId: 'Q9',
        description: 'Labels stigma, anther, style, and ovary cleanly',
        maxHalfMarks: 2,
        acceptedEquivalents: ['4 labels present'],
      },
    ],
  },
  {
    questionId: 'Q11',
    numberLabel: 'Q11',
    section: 'Section A · Biology',
    questionType: 'theory',
    prompt: 'Identify the organisms (a) Hydra and (b) Bryophyllum and state their respective modes of asexual reproduction.',
    maxHalfMarks: 4,
    paperPage: 2,
    keyPage: 1,
    expectedAnswer: '(a) Hydra -> budding; (b) Bryophyllum -> vegetative propagation via leaf buds (multicellular).',
    criteria: [
      {
        criterionId: 'Q11.C1',
        questionId: 'Q11',
        description: 'Identifies both organisms (a) Hydra and (b) Bryophyllum',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Hydra', 'Bryophyllum'],
      },
      {
        criterionId: 'Q11.C2',
        questionId: 'Q11',
        description: 'Distinguishes budding (Hydra) from leaf vegetative propagation (Bryophyllum)',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Vegetative propagation by leaf buds'],
      },
    ],
  },
  {
    questionId: 'Q12',
    numberLabel: 'Q12',
    section: 'Section A · Biology (OR Choice A)',
    questionType: 'theory',
    prompt: 'Attempt either Q12 or Q13: Name the digestive enzymes secreted by pancreas and explain the role of bile juice from liver.',
    maxHalfMarks: 6,
    choiceGroupId: 'CH-12-13',
    optionLabel: 'Option A',
    paperPage: 2,
    keyPage: 2,
    expectedAnswer: 'Trypsin (proteins), amylase (starch), lipase (fats); liver bile makes medium alkaline and emulsifies fats.',
    criteria: [
      {
        criterionId: 'Q12.C1',
        questionId: 'Q12',
        description: 'Names pancreatic enzymes (trypsin, amylase, lipase) and substrates',
        maxHalfMarks: 3,
        acceptedEquivalents: ['Trypsin + Amylase + Lipase'],
      },
      {
        criterionId: 'Q12.C2',
        questionId: 'Q12',
        description: 'Explains bile alkaline pH and emulsification of fat globules',
        maxHalfMarks: 3,
        acceptedEquivalents: ['Alkaline + Emulsification'],
      },
    ],
  },
  {
    questionId: 'Q13',
    numberLabel: 'Q13',
    section: 'Section A · Biology (OR Choice B)',
    questionType: 'theory',
    prompt: 'OR: Explain how CFCs deplete the ozone layer and distinguish a natural ecosystem from a crop field.',
    maxHalfMarks: 6,
    choiceGroupId: 'CH-12-13',
    optionLabel: 'Option B',
    paperPage: 2,
    keyPage: 2,
    expectedAnswer: 'CFCs release free Cl radicals depleting O3; natural ecosystem self-sustains vs crop field artificial/man-made.',
    criteria: [
      {
        criterionId: 'Q13.C1',
        questionId: 'Q13',
        description: 'Names CFCs (not Cl2 gas alone) for stratospheric ozone depletion',
        maxHalfMarks: 3,
        acceptedEquivalents: ['Chlorofluorocarbons (CFCs)'],
        ambiguousResolution: 'open',
      },
      {
        criterionId: 'Q13.C2',
        questionId: 'Q13',
        description: 'Compares natural self-sustaining ecosystem vs man-made crop field',
        maxHalfMarks: 3,
        acceptedEquivalents: ['Self-sustaining vs farmer maintained'],
      },
    ],
  },
  {
    questionId: 'Q28',
    numberLabel: 'Q28',
    section: 'Section B · Chemistry',
    questionType: 'equation',
    prompt: 'Write the chemical formula of Plaster of Paris, define water of crystallisation, and write the balanced equation for bleaching powder preparation.',
    maxHalfMarks: 8,
    paperPage: 3,
    keyPage: 2,
    expectedAnswer: 'CaSO4·1/2H2O; fixed water molecules in salt crystal; Ca(OH)2(s) + Cl2(g) -> CaOCl2(s) + H2O(l).',
    criteria: [
      {
        criterionId: 'Q28.C1',
        questionId: 'Q28',
        description: 'Formula CaSO4·1/2H2O (Calcium sulphate hemihydrate)',
        maxHalfMarks: 2,
        acceptedEquivalents: ['CaSO4.1/2H2O'],
      },
      {
        criterionId: 'Q28.C2',
        questionId: 'Q28',
        description: 'Defines water of crystallisation with example',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Fixed number of water molecules per formula unit'],
      },
      {
        criterionId: 'Q28.C3',
        questionId: 'Q28',
        description: 'Balanced bleaching powder equation including + H2O and state symbols',
        maxHalfMarks: 4,
        requiresStateSymbol: true,
        acceptedEquivalents: ['Ca(OH)2 + Cl2 -> CaOCl2 + H2O'],
        ambiguousResolution: 'open',
      },
    ],
  },
  {
    questionId: 'Q35',
    numberLabel: 'Q35',
    section: 'Section C · Physics',
    questionType: 'diagram',
    prompt: 'State two causes of hypermetropia, draw the defect ray diagram, and show correction using an appropriate lens.',
    maxHalfMarks: 6,
    paperPage: 4,
    keyPage: 3,
    expectedAnswer: 'Focal length too long / eyeball too small; image behind retina; corrected with converging convex lens.',
    criteria: [
      {
        criterionId: 'Q35.C1',
        questionId: 'Q35',
        description: 'States both causes (focal length too long & eyeball too small)',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Long focal length + small eyeball'],
      },
      {
        criterionId: 'Q35.C2',
        questionId: 'Q35',
        description: 'Draws hypermetropic defect ray diagram forming image behind retina',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Image behind retina'],
      },
      {
        criterionId: 'Q35.C3',
        questionId: 'Q35',
        description: 'Draws convex (converging) lens correction bringing rays onto retina',
        maxHalfMarks: 2,
        acceptedEquivalents: ['Convex converging lens'],
      },
    ],
  },
  {
    questionId: 'Q39',
    numberLabel: 'Q39',
    section: 'Section C · Physics',
    questionType: 'theory',
    prompt: 'State Ohm law mathematically, interpret the linear V-I graph, and justify which resistor (A or B) has higher rating.',
    maxHalfMarks: 10,
    paperPage: 4,
    keyPage: 3,
    expectedAnswer: 'V proportional to I at constant temperature (V = IR, NOT V proportional to R); straight line through origin; justify via slope R = V/I.',
    criteria: [
      {
        criterionId: 'Q39.C1',
        questionId: 'Q39',
        description: 'States Ohm law accurately (V ∝ I at constant T, V = IR)',
        maxHalfMarks: 4,
        acceptedEquivalents: ['V proportional to I at constant T'],
      },
      {
        criterionId: 'Q39.C2',
        questionId: 'Q39',
        description: 'Interprets straight-line V-I graph & justifies resistor choice from slope R = V/I',
        maxHalfMarks: 6,
        acceptedEquivalents: ['Slope V/I gives resistance R'],
      },
    ],
  },
]

export const PILOT_EXAMS: ExamRecord[] = [
  {
    examId: 'exm_cbse_sci_mock4',
    title: 'CBSE Class 10 Science Pre-Board Mock 4',
    board: 'CBSE',
    className: 'Class 10-A',
    subject: 'Science (086)',
    maxHalfMarks: 160,
    nextTestAt: '2026-12-12T09:30:00+05:30',
    timezone: 'Asia/Kolkata',
    edition: 'NCERT-2025',
    rubricRevisionId: 'rub_mock4_v1',
    rubricStatus: 'approved',
    rubricVersion: 1,
    sources: {
      paper: { filename: 'CBSE_10_Science_Mock4_Paper.pdf', status: 'parsed', pages: 4 },
      key: { filename: 'CBSE_10_Science_Mock4_Key.pdf', status: 'matched', pages: 3 },
      textbook: { edition: 'NCERT-2025', status: 'indexed', sectionsIndexed: 5 },
    },
    questions: PILOT_QUESTIONS,
  },
  {
    examId: 'exm_draft_chem',
    title: 'CBSE Class 10 Science Unit Test 5 (Carbon & Electricity)',
    board: 'CBSE',
    className: 'Class 10-B',
    subject: 'Science (086)',
    maxHalfMarks: 160,
    nextTestAt: '2026-12-16T09:30:00+05:30',
    timezone: 'Asia/Kolkata',
    edition: 'NCERT-2025',
    rubricRevisionId: null,
    rubricStatus: 'needs_review',
    rubricVersion: 0,
    sources: {
      paper: { filename: 'UnitTest5_Paper.pdf', status: 'parsed', pages: 3 },
      key: { filename: 'UnitTest5_Key.pdf', status: 'matched', pages: 2 },
      textbook: { edition: 'NCERT-2025', status: 'indexed', sectionsIndexed: 5 },
    },
    questions: PILOT_QUESTIONS,
  },
]

export const PILOT_BATCHES: BatchRecord[] = [
  {
    batchId: 'bat_sci_mock_12',
    examId: 'exm_cbse_sci_mock4',
    examTitle: 'CBSE Class 10 Science Pre-Board Mock 4',
    className: 'Class 10-A',
    subject: 'Science (086)',
    nextTestAt: '2026-12-12T09:30:00+05:30',
    timezone: 'Asia/Kolkata',
    status: 'active',
    totalRosterCount: 60,
    submittedCount: 60,
    scoredCount: 55,
    releasedCount: 0,
    lastCheckpoint: '2026-12-09T11:40:00+05:30',
  },
  {
    batchId: 'bat_sci_mock_11',
    examId: 'exm_cbse_sci_mock4',
    examTitle: 'CBSE Class 10 Science Pre-Board Mock 3',
    className: 'Class 10-B',
    subject: 'Science (086)',
    nextTestAt: '2026-12-05T09:30:00+05:30',
    timezone: 'Asia/Kolkata',
    status: 'released',
    totalRosterCount: 32,
    submittedCount: 32,
    scoredCount: 32,
    releasedCount: 32,
    lastCheckpoint: '2026-12-06T18:10:00+05:30',
  },
]

function buildBaseQuestions(
  srevId: string,
  opts?: {
    q4UnitInFullPageOnly?: boolean
    q9BudgetBlocked?: boolean
    vivaanProfile?: boolean
    q12ApprovedChoice?: boolean
    missingPage4?: boolean
    allCleanReady?: boolean
  },
): Record<string, QuestionEvalRecord> {
  const clean = Boolean(opts?.allCleanReady)
  return {
    Q4: {
      questionId: 'Q4',
      scriptRevisionId: srevId,
      answerStatus: 'answered',
      confidence: opts?.q4UnitInFullPageOnly ? 0.62 : 0.94,
      pageNumbers: [1],
      extractedText: opts?.q4UnitInFullPageOnly
        ? 'V = I * R = 0.5 * 12 = 6  [crop edge near right margin]'
        : 'V = I * R = 0.5 * 12 = 6 (unit missing)',
      unresolvedSymbols: opts?.q4UnitInFullPageOnly ? ['right-margin token clipped in crop; visible on Full Page'] : [],
      regions: [{ id: 'reg_q4_1', pageNumber: 1, label: 'Q4 Calculation', bbox: [0.09, 0.13, 0.92, 0.24], kind: 'unit' }],
      criterionMarks: {
        'Q4.C1': 1,
        'Q4.C2': 2,
        'Q4.C3': clean ? 1 : opts?.q4UnitInFullPageOnly || opts?.vivaanProfile ? null : 0,
      },
      criterionReasons: {
        'Q4.C1': 'Formula V = IR clearly stated.',
        'Q4.C2': 'Substitution and numerical result 6 correct.',
        'Q4.C3': clean ? 'SI unit V present.' : opts?.q4UnitInFullPageOnly ? 'Unit clipped in narrow crop; inspect full page.' : 'SI unit V missing on calculation.',
      },
      answerRevision: 1,
    },
    Q8: {
      questionId: 'Q8',
      scriptRevisionId: srevId,
      answerStatus: 'answered',
      confidence: 0.98,
      pageNumbers: [1],
      extractedText: 'Q8. Option (C)',
      unresolvedSymbols: [],
      regions: [{ id: 'reg_q8_1', pageNumber: 1, label: 'Q8 MCQ', bbox: [0.08, 0.34, 0.62, 0.44], kind: 'mcq' }],
      criterionMarks: { 'Q8.C1': 2 },
      criterionReasons: { 'Q8.C1': 'Option (C) matches key.' },
      answerRevision: 1,
    },
    Q9: {
      questionId: 'Q9',
      scriptRevisionId: srevId,
      answerStatus: opts?.q9BudgetBlocked ? 'needs_review' : 'answered',
      confidence: opts?.q9BudgetBlocked ? 0.49 : 0.92,
      pageNumbers: [2],
      extractedText: 'L.S. of flower diagram labelled: stigma, petal, sepal, ovary',
      unresolvedSymbols: opts?.q9BudgetBlocked ? ['Q9 diagram label needs tutor review (2nd read budget capped)'] : [],
      regions: [{ id: 'reg_q9_1', pageNumber: 2, label: 'Q9 Flower L.S.', bbox: [0.1, 0.1, 0.85, 0.48], kind: 'diagram' }],
      criterionMarks: {
        'Q9.C1': 2,
        'Q9.C2': opts?.q9BudgetBlocked ? null : 2,
      },
      criterionReasons: {
        'Q9.C1': 'Diagram silhouette clear.',
        'Q9.C2': opts?.q9BudgetBlocked ? 'Budget blocked second read on endpoint labels.' : 'Reproductive labels checked.',
      },
      budgetBlockedSecondRead: Boolean(opts?.q9BudgetBlocked),
      answerRevision: 1,
    },
    Q11: {
      questionId: 'Q11',
      scriptRevisionId: srevId,
      answerStatus: opts?.vivaanProfile ? 'needs_review' : 'answered',
      confidence: opts?.vivaanProfile ? 0.68 : 0.94,
      pageNumbers: [1],
      extractedText: opts?.vivaanProfile
        ? 'a) Hydra b) Bryophyllum. The process commonly shown in both fig. is Budding. They are unicellular organisms.'
        : 'a) Hydra (budding) b) Bryophyllum (vegetative propagation via leaf buds).',
      unresolvedSymbols: [],
      regions: [{ id: 'reg_q11_1', pageNumber: 1, label: 'Q11 Answer', bbox: [0.09, 0.28, 0.92, 0.44], kind: 'answer' }],
      criterionMarks: {
        'Q11.C1': 2,
        'Q11.C2': clean ? 2 : opts?.vivaanProfile ? null : 2,
      },
      criterionReasons: {
        'Q11.C1': 'Both Hydra and Bryophyllum identified.',
        'Q11.C2': opts?.vivaanProfile ? 'Student wrote both show budding & are unicellular.' : 'Distinction clear.',
      },
      answerRevision: 1,
    },
    Q12: {
      questionId: 'Q12',
      scriptRevisionId: srevId,
      answerStatus: 'answered',
      confidence: 0.91,
      pageNumbers: [2],
      extractedText: 'Pancreas secretes lipase, amylase, trypsin; liver secretes bile juice making food alkaline and emulsifying fats.',
      unresolvedSymbols: [],
      regions: [
        { id: 'reg_q12_1', pageNumber: 2, label: 'Q12 Digestives', bbox: [0.08, 0.52, 0.92, 0.78], kind: 'answer' },
        ...(opts?.q12ApprovedChoice
          ? [{ id: 'reg_q12_cont', pageNumber: 2, label: 'Continuation (natural vs crop)', bbox: [0.08, 0.79, 0.92, 0.92] as [number, number, number, number], kind: 'answer' as const }]
          : []),
      ],
      criterionMarks: { 'Q12.C1': 3, 'Q12.C2': 3 },
      criterionReasons: { 'Q12.C1': 'All three pancreatic enzymes listed.', 'Q12.C2': 'Alkaline medium & emulsification accurate.' },
      selectedChoice: true,
      answerRevision: 1,
    },
    Q13: {
      questionId: 'Q13',
      scriptRevisionId: srevId,
      answerStatus: 'confirmed_blank',
      confidence: 0.95,
      pageNumbers: [],
      extractedText: opts?.q12ApprovedChoice ? '[OR Option B unselected; check continuation line on p.2]' : 'OR option not selected.',
      unresolvedSymbols: [],
      regions: [],
      criterionMarks: { 'Q13.C1': 0, 'Q13.C2': 0 },
      criterionReasons: { 'Q13.C1': 'Unselected OR choice.', 'Q13.C2': 'Unselected OR choice.' },
      selectedChoice: false,
      answerRevision: 1,
    },
    Q28: {
      questionId: 'Q28',
      scriptRevisionId: srevId,
      answerStatus: opts?.vivaanProfile ? 'needs_review' : 'answered',
      confidence: opts?.vivaanProfile ? 0.71 : 0.93,
      pageNumbers: [3],
      extractedText: opts?.vivaanProfile
        ? 'a) CaSO4 . 1/2 H2O Calcium Sulphate Hemihydrate; c) water of crystallization; ii) Ca(OH)2 + Cl2 -> CaOCl2'
        : 'a) CaSO4.1/2H2O; c) fixed H2O molecules; Ca(OH)2(s) + Cl2(g) -> CaOCl2(s) + H2O(l)',
      unresolvedSymbols: opts?.vivaanProfile ? ['+ H2O missing on RHS of bleaching powder reaction'] : [],
      regions: [{ id: 'reg_q28_1', pageNumber: 3, label: 'Q28 Bleaching Powder', bbox: [0.08, 0.25, 0.92, 0.65], kind: 'equation' }],
      criterionMarks: {
        'Q28.C1': 2,
        'Q28.C2': 2,
        'Q28.C3': clean ? 4 : opts?.vivaanProfile ? null : 4,
      },
      criterionReasons: {
        'Q28.C1': 'Formula & name accurate.',
        'Q28.C2': 'Definition accurate.',
        'Q28.C3': opts?.vivaanProfile ? 'Missing + H2O product and state symbols.' : 'Balanced with state symbols.',
      },
      answerRevision: 1,
    },
    Q35: {
      questionId: 'Q35',
      scriptRevisionId: srevId,
      answerStatus: opts?.vivaanProfile ? 'needs_review' : 'answered',
      confidence: opts?.vivaanProfile ? 0.61 : 0.9,
      pageNumbers: [4],
      extractedText: opts?.missingPage4
        ? '[Page 4 missing from uploaded scan]'
        : opts?.vivaanProfile
          ? 'i) focal length too long ii) eyeball too short. [Concave lens drawn] "The convex lens here diverges the light rays"'
          : 'Causes & convex lens converging rays cleanly onto retina.',
      unresolvedSymbols: opts?.missingPage4 ? ['Page 4 missing'] : opts?.vivaanProfile ? ['Diagram shows concave lens while caption says convex diverges'] : [],
      regions: opts?.missingPage4 ? [] : [{ id: 'reg_q35_1', pageNumber: 4, label: 'Q35 Ray Diagram', bbox: [0.1, 0.12, 0.9, 0.55], kind: 'diagram' }],
      criterionMarks: {
        'Q35.C1': opts?.missingPage4 ? null : 2,
        'Q35.C2': opts?.missingPage4 ? null : 2,
        'Q35.C3': opts?.missingPage4 || opts?.vivaanProfile ? null : 2,
      },
      criterionReasons: {
        'Q35.C1': opts?.missingPage4 ? 'Awaiting page 4.' : 'Both anatomical causes stated.',
        'Q35.C2': opts?.missingPage4 ? 'Awaiting page 4.' : 'Defect ray diagram correct.',
        'Q35.C3': opts?.missingPage4 ? 'Awaiting page 4.' : opts?.vivaanProfile ? 'Drew concave lens & wrote convex diverges.' : 'Convex lens diagram accurate.',
      },
      answerRevision: 1,
    },
    Q39: {
      questionId: 'Q39',
      scriptRevisionId: srevId,
      answerStatus: opts?.vivaanProfile ? 'needs_review' : 'answered',
      confidence: opts?.vivaanProfile ? 0.64 : 0.91,
      pageNumbers: [4],
      extractedText: opts?.missingPage4
        ? '[Page 4 missing from uploaded scan]'
        : opts?.vivaanProfile
          ? "Ohm's law: V proportional I & V proportional R, so V = RI. Straight line graph. ii) B is better."
          : 'V proportional I at constant T (V = IR); slope R = V/I proves resistor B has higher rating.',
      unresolvedSymbols: [],
      regions: opts?.missingPage4 ? [] : [{ id: 'reg_q39_1', pageNumber: 4, label: 'Q39 Ohm Law', bbox: [0.08, 0.6, 0.92, 0.92], kind: 'answer' }],
      criterionMarks: {
        'Q39.C1': opts?.missingPage4 || opts?.vivaanProfile ? null : 4,
        'Q39.C2': opts?.missingPage4 || opts?.vivaanProfile ? null : 6,
      },
      criterionReasons: {
        'Q39.C1': opts?.vivaanProfile ? 'Incorrectly stated V proportional R inside Ohm law.' : 'Exact statement.',
        'Q39.C2': opts?.vivaanProfile ? 'Straight line right, but "B is better" lacks slope calculation.' : 'Justified.',
      },
      answerRevision: 1,
    },
  }
}

function buildPilotScripts(): { scripts: ScriptRecord[]; reviewItems: ReviewItemRecord[] } {
  const scripts: ScriptRecord[] = []
  const reviewItems: ReviewItemRecord[] = []

  // Featured scripts (STU-104 Vivaan, STU-105 Ananya, STU-106 Rohan OR-move, STU-109 & STU-110 duplicate conflict, STU-160 missing page)
  const addReview = (r: Omit<ReviewItemRecord, 'reviewItemId'> & { id?: string }) => {
    reviewItems.push({
      reviewItemId: r.id ?? `rev_${r.scriptId}_${r.questionId}_${r.criterionId ?? 'gen'}`,
      ...r,
    })
  }

  // 1. Vivaan Bansal (STU-104) - flagship needs_review script with rich CBSE handwriting issues
  scripts.push({
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    batchId: 'bat_sci_mock_12',
    studentRef: 'STU-104',
    displayName: 'Vivaan Bansal',
    filename: 'paper1_vivaan_11p.pdf',
    sha256: 'sha256_vivaan_11p_aa01',
    pageCount: 11,
    expectedPages: 11,
    bindingStatus: 'valid',
    coverObservedName: 'Vivaan Bansal Test S-A (p.11 duplicate cover check)',
    blocksRelease: false,
    processingStatus: 'verified',
    scoreApprovalStatus: 'pending',
    scoreRevision: null,
    feedback: null,
    latestReportRevisionId: null,
    released: false,
    questions: buildBaseQuestions('srev_mock4_104_r1', { vivaanProfile: true }),
    pagePreviews: {
      1: {
        qualityFlags: ['clipped_right_margin'],
        handwritingLines: [
          'Vivaan Bansal Test   S-A',
          'Q4. V = I * R = 0.5 * 12 = 6   [no unit]',
          'Q8. Option (C)',
          'Q11. a) Hydra  b) Bryophyllum',
          'The process commonly shown is Budding. They are unicellular.',
        ],
      },
      2: {
        qualityFlags: [],
        handwritingLines: [
          'Q9. Diagram L.S. of flower: stigma, petal, sepal, ovary',
          'Q12. Pancreas secretes lipase, amylase, trypsin.',
          'Liver secretes bile juice -> alkaline + fat emulsification.',
        ],
        diagramHint: 'Flower L.S. diagram',
      },
      3: {
        qualityFlags: [],
        handwritingLines: [
          'Q28. a) CaSO4 . 1/2 H2O Calcium Sulphate Hemihydrate',
          'c) Water of crystallization: fixed water molecules',
          'ii) Ca(OH)2 + Cl2 -> CaOCl2   [missing + H2O]',
        ],
      },
      4: {
        qualityFlags: [],
        handwritingLines: [
          'Q35. i) focal length too long  ii) eyeball too short',
          '[Concave lens drawn] The convex lens diverges light rays',
          'Q39. Ohm law: V proportional I & V proportional R, V = RI. B is better.',
        ],
        diagramHint: 'Hypermetropia concave/convex mismatch',
      },
    },
  })

  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    studentRef: 'STU-104',
    questionId: 'Q4',
    criterionId: 'Q4.C3',
    signalType: 'low_confidence',
    severity: 'high',
    reason: 'SI unit missing on final answer (6); confirm 0/0.5 on unit criterion.',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    studentRef: 'STU-104',
    questionId: 'Q11',
    criterionId: 'Q11.C2',
    signalType: 'disagreement',
    severity: 'high',
    reason: 'Student wrote both Hydra and Bryophyllum show budding & are unicellular.',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    studentRef: 'STU-104',
    questionId: 'Q28',
    criterionId: 'Q28.C3',
    signalType: 'low_confidence',
    severity: 'high',
    reason: 'Bleaching powder equation omits + H2O and state symbols.',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    studentRef: 'STU-104',
    questionId: 'Q35',
    criterionId: 'Q35.C3',
    signalType: 'disagreement',
    severity: 'high',
    reason: 'Drawn lens is concave while caption describes convex lens diverging rays.',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_vivaan_104',
    scriptRevisionId: 'srev_mock4_104_r1',
    studentRef: 'STU-104',
    questionId: 'Q39',
    criterionId: 'Q39.C1',
    signalType: 'disagreement',
    severity: 'high',
    reason: 'Incorrectly wrote V proportional R inside Ohm law statement.',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })

  // 2. STU-105 Ananya Verma (3 flags: crop misses 6 V, budget-blocked Q9 diagram, Q28)
  scripts.push({
    scriptId: 'scr_ananya_105',
    scriptRevisionId: 'srev_mock4_105_r1',
    batchId: 'bat_sci_mock_12',
    studentRef: 'STU-105',
    displayName: 'Ananya Verma',
    filename: 'STU-105_Ananya.pdf',
    sha256: 'sha256_ananya_105',
    pageCount: 4,
    expectedPages: 4,
    bindingStatus: 'valid',
    blocksRelease: false,
    processingStatus: 'verified',
    scoreApprovalStatus: 'pending',
    scoreRevision: null,
    feedback: null,
    latestReportRevisionId: null,
    released: false,
    questions: buildBaseQuestions('srev_mock4_105_r1', { q4UnitInFullPageOnly: true, q9BudgetBlocked: true }),
    pagePreviews: {
      1: {
        qualityFlags: [],
        handwritingLines: [
          'STU-105  Ananya Verma',
          'Q4. V = I * R = 0.5 * 12 = 6 V   [V sits right on margin edge]',
          'Q8. Option (C)',
          'Q11. a) Hydra (budding) b) Bryophyllum (vegetative leaf buds)',
        ],
      },
      2: {
        qualityFlags: ['second_read_budget_exhausted'],
        handwritingLines: [
          'Q9. Labelled flower L.S.: stigma, anther, style, ovary',
          'Q12. Pancreatic enzymes + bile salt emulsification.',
        ],
        diagramHint: 'Flower L.S. diagram',
      },
      3: {
        qualityFlags: [],
        handwritingLines: ['Q28. CaSO4.1/2H2O; Ca(OH)2(s) + Cl2(g) -> CaOCl2(s) + H2O(l)'],
      },
      4: {
        qualityFlags: [],
        handwritingLines: ['Q35. Convex lens ray diagram.', 'Q39. V = IR, slope R = V/I.'],
        diagramHint: 'Convex lens hypermetropia',
      },
    },
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_ananya_105',
    scriptRevisionId: 'srev_mock4_105_r1',
    studentRef: 'STU-105',
    questionId: 'Q4',
    criterionId: 'Q4.C3',
    signalType: 'low_confidence',
    severity: 'high',
    reason: 'Narrow crop may clip unit; open Full Page to verify "6 V".',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_ananya_105',
    scriptRevisionId: 'srev_mock4_105_r1',
    studentRef: 'STU-105',
    questionId: 'Q9',
    criterionId: 'Q9.C2',
    signalType: 'budget_blocked_second_read',
    severity: 'high',
    reason: 'Q9 diagram label needs tutor review (paid second read cap reached).',
    status: 'open',
    version: 1,
    blocksRelease: false,
  })

  // 3. STU-106 Rohan Kulkarni (Ready/Approved with Q12 + OR group continuation for Move Evidence walkthrough)
  const rohanQuestions = buildBaseQuestions('srev_mock4_106_r1', { q12ApprovedChoice: true, allCleanReady: true })
  scripts.push({
    scriptId: 'scr_rohan_106',
    scriptRevisionId: 'srev_mock4_106_r1',
    batchId: 'bat_sci_mock_12',
    studentRef: 'STU-106',
    displayName: 'Rohan Kulkarni',
    filename: 'STU-106_Rohan.pdf',
    sha256: 'sha256_rohan_106',
    pageCount: 4,
    expectedPages: 4,
    bindingStatus: 'valid',
    blocksRelease: false,
    processingStatus: 'ready',
    scoreApprovalStatus: 'locked',
    scoreRevision: 'srev_mock4_106_v1',
    feedback: {
      feedbackRevisionId: 'frev_mock4_106_v1',
      scriptRevisionId: 'srev_mock4_106_r1',
      scoreRevision: 'srev_mock4_106_v1',
      status: 'approved',
      summaryNote: 'Strong command across Physics and Chemistry sections; keep verifying OR group numbering.',
      items: [
        {
          questionId: 'Q4',
          issueKind: 'credit',
          diagnosisPending: false,
          awardedHalfMarks: 4,
          maxHalfMarks: 4,
          whatStudentWrote: 'V = I * R = 0.5 A * 12 ohm = 6 V',
          earnedAndLost: 'Earned 2 / 2 marks.',
          practicalCorrection: 'Full credit achieved; formula, substitution, and unit V present.',
          citation: PILOT_BOOKS['NCERT-2025'][3],
        },
      ],
    },
    latestReportRevisionId: 'rep_mock4_106_v1',
    released: false,
    questions: rohanQuestions,
    pagePreviews: {
      1: { qualityFlags: [], handwritingLines: ['STU-106 Rohan Kulkarni', 'Q4. V=IR=6V', 'Q8. (C)', 'Q11. Hydra/Bryophyllum'] },
      2: {
        qualityFlags: [],
        handwritingLines: [
          'Q9. Flower L.S. diagram',
          'Q12. Pancreas & liver bile enzymes.',
          '[Continuation line]: Natural ecosystem sustains itself vs farmer crop field.',
        ],
      },
      3: { qualityFlags: [], handwritingLines: ['Q28. Bleaching powder balanced + state symbols.'] },
      4: { qualityFlags: [], handwritingLines: ['Q35. Convex lens diagram.', 'Q39. Ohm law V=IR + slope.'] },
    },
  })

  // 4 & 5. STU-109 & STU-110 Identity Conflict ("Same PDF, two students")
  for (const [sid, sref, name, cover] of [
    ['scr_kabir_109', 'STU-109', 'Kabir Nair', 'Cover: Ryan / Kabir overlap'],
    ['scr_meera_110', 'STU-110', 'Meera Nair', 'Cover: Kabir Nair written on first page'],
  ] as const) {
    scripts.push({
      scriptId: sid,
      scriptRevisionId: `srev_mock4_${sid}_r1`,
      batchId: 'bat_sci_mock_12',
      studentRef: sref,
      displayName: name,
      filename: 'shared_duplicate_scan.pdf',
      sha256: 'sha256_duplicate_conflict_99ff',
      pageCount: 4,
      expectedPages: 4,
      bindingStatus: 'held_identity_conflict',
      conflictGroupId: 'CONF-109-110',
      coverObservedName: cover,
      blocksRelease: true,
      processingStatus: 'verified',
      scoreApprovalStatus: 'pending',
      scoreRevision: null,
      feedback: null,
      latestReportRevisionId: null,
      released: false,
      questions: buildBaseQuestions(`srev_mock4_${sid}_r1`, { allCleanReady: true }),
      pagePreviews: {
        1: { qualityFlags: ['identity_conflict'], handwritingLines: [`Duplicate PDF upload shared by ${sref} (${name})`] },
        2: { qualityFlags: [], handwritingLines: ['Page 2 content'] },
        3: { qualityFlags: [], handwritingLines: ['Page 3 content'] },
        4: { qualityFlags: [], handwritingLines: ['Page 4 content'] },
      },
    })
    addReview({
      batchId: 'bat_sci_mock_12',
      scriptId: sid,
      scriptRevisionId: `srev_mock4_${sid}_r1`,
      studentRef: sref,
      questionId: '',
      criterionId: null,
      signalType: 'identity_conflict',
      severity: 'blocker',
      reason: 'Identical PDF hash sha256_duplicate_conflict_99ff bound to STU-109 and STU-110.',
      status: 'open',
      version: 1,
      blocksRelease: true,
    })
  }

  // 6. STU-160 Devansh Kapoor (Missing page 4 -> "59 ready, 1 pending")
  scripts.push({
    scriptId: 'scr_devansh_160',
    scriptRevisionId: 'srev_mock4_160_r1',
    batchId: 'bat_sci_mock_12',
    studentRef: 'STU-160',
    displayName: 'Devansh Kapoor',
    filename: 'STU-160_Devansh_missing_p4.pdf',
    sha256: 'sha256_devansh_160',
    pageCount: 3,
    expectedPages: 4,
    bindingStatus: 'missing_pages',
    blocksRelease: true,
    processingStatus: 'verified',
    scoreApprovalStatus: 'pending',
    scoreRevision: null,
    feedback: null,
    latestReportRevisionId: null,
    released: false,
    questions: buildBaseQuestions('srev_mock4_160_r1', { missingPage4: true }),
    pagePreviews: {
      1: { qualityFlags: [], handwritingLines: ['STU-160 Devansh Kapoor', 'Q4. V=IR=6V', 'Q8. (C)', 'Q11. Hydra/Bryophyllum'] },
      2: { qualityFlags: [], handwritingLines: ['Q9. Flower L.S.', 'Q12. Digestive enzymes.'] },
      3: { qualityFlags: [], handwritingLines: ['Q28. Bleaching powder equation.'] },
    },
  })
  addReview({
    batchId: 'bat_sci_mock_12',
    scriptId: 'scr_devansh_160',
    scriptRevisionId: 'srev_mock4_160_r1',
    studentRef: 'STU-160',
    questionId: '',
    criterionId: null,
    signalType: 'missing_page',
    severity: 'blocker',
    reason: 'Uploaded 3 of 4 expected pages; Page 4 missing (Q35, Q39 blocked).',
    status: 'open',
    version: 1,
    blocksRelease: true,
  })

  // 7..60 Remainder of the 60-script cohort so batch totals and 59-ready/release tables are authentic!
  const extraNames = [
    'Aarav Sharma', 'Ishaan Gupta', 'Diya Patel', 'Saanvi Mehta', 'Arjun Nair', 'Kavya Joshi',
    'Reyansh Singh', 'Aditi Rao', 'Vihaan Iyer', 'Myra Kapoor', 'Aditya Verma', 'Nisha Menon',
    'Siddharth Roy', 'Prisha Das', 'Karan Malhotra', 'Tanvi Kulkarni', 'Rishi Jain', 'Anika Bose',
    'Yash Tiwari', 'Ira Choudhary', 'Shaurya Bhat', 'Megha Pillai', 'Harsh Saxena', 'Rhea Desai',
    'Nikhil Dubey', 'Tara Sengupta', 'Manav Bansal', 'Sneha Krishnan', 'Pranav Hegde', 'Nandini Goel',
    'Vikram Shetty', 'Kritika Arora', 'Omkar Pawar', 'Pooja Nambiar', 'Kunal Chatterjee', 'Zoya Khan',
    'Atharv Mishra', 'Shruti Kulkarni', 'Dhruv Agarwal', 'Bhavya Rao', 'Varun Kapoor', 'Esha Sharma',
    'Gaurav Pandey', 'Lavanya Nair', 'Aryan Joshi', 'Neha Sinha', 'Mohit Goyal', 'Ritu Verma',
    'Samarth Deshmukh', 'Divya Iyer', 'Tushar Jain', 'Pari Malhotra', 'Naveen Menon', 'Simran Kaur',
  ]

  extraNames.forEach((name, idx) => {
    const rawNum = 111 + idx
    const num = rawNum >= 160 ? rawNum + 1 : rawNum
    const sid = `scr_stu_${num}`
    const sref = `STU-${num}`
    const srev = `srev_mock4_${num}_r1`
    const awaitingFeedback = idx === 0 // One script with locked score awaiting feedback approval (Walkthrough #7)
    const cleanQ = buildBaseQuestions(srev, { allCleanReady: true })

    scripts.push({
      scriptId: sid,
      scriptRevisionId: srev,
      batchId: 'bat_sci_mock_12',
      studentRef: sref,
      displayName: name,
      filename: `${sref}_${name.split(' ')[0]}.pdf`,
      sha256: `sha256_${num}_clean`,
      pageCount: 4,
      expectedPages: 4,
      bindingStatus: 'valid',
      blocksRelease: false,
      processingStatus: 'ready',
      scoreApprovalStatus: 'locked',
      scoreRevision: `srev_mock4_${num}_v1`,
      feedback: {
        feedbackRevisionId: `frev_mock4_${num}_v1`,
        scriptRevisionId: srev,
        scoreRevision: `srev_mock4_${num}_v1`,
        status: awaitingFeedback ? 'awaiting_review' : 'approved',
        summaryNote: 'Approved score: 40 / 40 marks on sample focus questions (76 / 80 overall mock equivalent).',
        items: [
          {
            questionId: 'Q28',
            issueKind: 'slip',
            diagnosisPending: false,
            awardedHalfMarks: 7,
            maxHalfMarks: 8,
            whatStudentWrote: 'Ca(OH)2 + Cl2 -> CaOCl2 + H2O (omitted state symbols)',
            earnedAndLost: 'Earned 3.5 / 4 marks; deducted 0.5 mark for missing state symbols.',
            practicalCorrection: 'Include (s), (g), (l) state symbols in board chemistry equations.',
            citation: PILOT_BOOKS['NCERT-2025'][0],
          },
        ],
      },
      latestReportRevisionId: awaitingFeedback ? null : `rep_mock4_${num}_v1`,
      released: false,
      questions: cleanQ,
      pagePreviews: {
        1: { qualityFlags: [], handwritingLines: [`${sref} ${name}`, 'Q4. V=IR=6V', 'Q8. (C)', 'Q11. Hydra/Bryophyllum'] },
        2: { qualityFlags: [], handwritingLines: ['Q9. Flower L.S.', 'Q12. Pancreas & bile'] },
        3: { qualityFlags: [], handwritingLines: ['Q28. Ca(OH)2 + Cl2 -> CaOCl2 + H2O'] },
        4: { qualityFlags: [], handwritingLines: ['Q35. Convex lens', 'Q39. Ohm law V=IR'] },
      },
    })
  })

  // One already-released batch script for Tutor Reports Index R & Student Report 09
  scripts.push({
    scriptId: 'scr_mock3_vivaan',
    scriptRevisionId: 'srev_mock3_vivaan_r1',
    batchId: 'bat_sci_mock_11',
    studentRef: 'STU-104',
    displayName: 'Vivaan Bansal',
    filename: 'mock3_vivaan.pdf',
    sha256: 'sha256_mock3_vivaan',
    pageCount: 11,
    expectedPages: 11,
    bindingStatus: 'valid',
    blocksRelease: false,
    processingStatus: 'ready',
    scoreApprovalStatus: 'locked',
    scoreRevision: 'srev_mock3_vivaan_v1',
    feedback: {
      feedbackRevisionId: 'frev_mock3_vivaan_v1',
      scriptRevisionId: 'srev_mock3_vivaan_r1',
      scoreRevision: 'srev_mock3_vivaan_v1',
      status: 'approved',
      summaryNote: 'Solid improvement in numericals; review lens convergence and bleaching powder by-products.',
      items: [
        {
          questionId: 'Q11',
          issueKind: 'conceptual_gap',
          diagnosisPending: false,
          awardedHalfMarks: 2,
          maxHalfMarks: 4,
          whatStudentWrote: 'a) Hydra b) Bryophyllum — both show budding and are unicellular.',
          earnedAndLost: 'Earned 1 / 2 marks; lost 1 mark on vegetative propagation distinction.',
          practicalCorrection: 'Hydra reproduces by budding; Bryophyllum reproduces by vegetative propagation via leaf margin buds (multicellular).',
          citation: PILOT_BOOKS['NCERT-2025'][1],
        },
        {
          questionId: 'Q28',
          issueKind: 'slip',
          diagnosisPending: false,
          awardedHalfMarks: 6,
          maxHalfMarks: 8,
          whatStudentWrote: 'CaSO4.1/2H2O; ii) Ca(OH)2 + Cl2 -> CaOCl2',
          earnedAndLost: 'Earned 3 / 4 marks; missing + H2O product and state symbols.',
          practicalCorrection: 'Always write the complete balanced equation Ca(OH)2(s) + Cl2(g) -> CaOCl2(s) + H2O(l).',
          citation: PILOT_BOOKS['NCERT-2025'][0],
        },
        {
          questionId: 'Q35',
          issueKind: 'conceptual_gap',
          diagnosisPending: false,
          awardedHalfMarks: 4,
          maxHalfMarks: 6,
          whatStudentWrote: 'Causes accurate; drew concave lens while writing "convex lens diverges".',
          earnedAndLost: 'Earned 2 / 3 marks; lost 1 mark on corrective lens ray diagram.',
          practicalCorrection: 'Hypermetropia requires a converging (convex) lens, which converges incoming rays onto the retina.',
          citation: PILOT_BOOKS['NCERT-2025'][2],
        },
      ],
    },
    latestReportRevisionId: 'rep_mock3_vivaan_v1',
    released: true,
    questions: buildBaseQuestions('srev_mock3_vivaan_r1', { allCleanReady: true }),
    pagePreviews: {
      1: { qualityFlags: [], handwritingLines: ['Mock 3 Script'] },
    },
  })

  return { scripts, reviewItems }
}

const _built = buildPilotScripts()
export const INITIAL_SCRIPTS: ScriptRecord[] = _built.scripts
export const INITIAL_REVIEW_ITEMS: ReviewItemRecord[] = _built.reviewItems

const sampleFeedbackItems: ScriptFeedbackItem[] = _built.scripts.find((s) => s.scriptId === 'scr_mock3_vivaan')!.feedback!.items

export const INITIAL_RECEIPTS: ReleaseReceiptRecord[] = [
  {
    releaseId: 'rel_mock3_001',
    batchId: 'bat_sci_mock_11',
    requestKey: 'mock3-initial-release',
    destination: 'sandbox',
    releasedBy: 'tutor_anjali',
    releasedAt: '2026-12-06T18:10:00+05:30',
    deliveries: [
      {
        deliveryId: 'del_mock3_vivaan',
        reportRevisionId: 'rep_mock3_vivaan_v1',
        recipientRef: 'STU-104',
        studentDisplayName: 'Vivaan Bansal',
        destination: 'sandbox',
        status: 'confirmed',
      },
    ],
    reportSnapshots: {
      rep_mock3_vivaan_v1: {
        reportRevisionId: 'rep_mock3_vivaan_v1',
        releaseId: 'rel_mock3_001',
        batchId: 'bat_sci_mock_11',
        scriptId: 'scr_mock3_vivaan',
        scriptRevisionId: 'srev_mock3_vivaan_r1',
        recipientRef: 'STU-104',
        examTitle: 'CBSE Class 10 Science Pre-Board Mock 3',
        className: 'Class 10-B',
        centreName: 'Pragati Education',
        releasedAt: '2026-12-06T18:10:00+05:30',
        scoreRevision: 'srev_mock3_vivaan_v1',
        feedbackRevisionId: 'frev_mock3_vivaan_v1',
        version: 1,
        isAmended: false,
        supersedesReportRevisionId: null,
        totalHalfMarks: 32,
        maxHalfMarks: 40,
        summaryNote: 'Solid improvement in numericals; review lens convergence and bleaching powder by-products.',
        questionMarks: [
          { questionId: 'Q4', prompt: 'Ohm law numerical (V = IR) with unit', awardedHalfMarks: 4, maxHalfMarks: 4 },
          { questionId: 'Q8', prompt: 'Assertion-Reason on reflex arc', awardedHalfMarks: 2, maxHalfMarks: 2 },
          { questionId: 'Q9', prompt: 'Labelled diagram of L.S. flower', awardedHalfMarks: 4, maxHalfMarks: 4 },
          { questionId: 'Q11', prompt: 'Hydra & Bryophyllum asexual reproduction', awardedHalfMarks: 2, maxHalfMarks: 4 },
          { questionId: 'Q12', prompt: 'Pancreatic enzymes & liver bile', awardedHalfMarks: 6, maxHalfMarks: 6 },
          { questionId: 'Q28', prompt: 'Plaster of Paris & bleaching powder equation', awardedHalfMarks: 6, maxHalfMarks: 8 },
          { questionId: 'Q35', prompt: 'Hypermetropia causes & convex lens correction', awardedHalfMarks: 4, maxHalfMarks: 6 },
          { questionId: 'Q39', prompt: 'Ohm law V-I graph & resistor justification', awardedHalfMarks: 4, maxHalfMarks: 6 },
        ],
        revisionAdvice: sampleFeedbackItems,
      },
    },
  },
]

export function computeQuestionTotalHalfMarks(q: QuestionEvalRecord, spec: QuestionSpec): number | null {
  let sum = 0
  for (const c of spec.criteria) {
    const val = q.criterionMarks[c.criterionId]
    if (val === null || val === undefined) return null
    sum += val
  }
  return sum
}

export function computeScriptAggregateHalfMarks(script: ScriptRecord, exam: ExamRecord): { awarded: number | null; max: number; pendingQuestions: string[] } {
  let awarded = 0
  let max = 0
  const pendingQuestions: string[] = []
  const seenChoiceGroups = new Set<string>()

  for (const spec of exam.questions) {
    if (spec.choiceGroupId) {
      if (seenChoiceGroups.has(spec.choiceGroupId)) continue
      seenChoiceGroups.add(spec.choiceGroupId)
      const groupSpecs = exam.questions.filter((q) => q.choiceGroupId === spec.choiceGroupId)
      const groupMax = Math.max(...groupSpecs.map((g) => g.maxHalfMarks))
      max += groupMax
      if (script.pendingChoiceGroupId === spec.choiceGroupId) {
        pendingQuestions.push(...groupSpecs.map((g) => g.questionId))
        continue
      }
      const chosen = groupSpecs.find((g) => script.questions[g.questionId]?.selectedChoice) ?? groupSpecs[0]
      const qEval = script.questions[chosen.questionId]
      const qTotal = qEval ? computeQuestionTotalHalfMarks(qEval, chosen) : null
      if (qTotal === null) pendingQuestions.push(chosen.questionId)
      else awarded += qTotal
      continue
    }

    max += spec.maxHalfMarks
    const qEval = script.questions[spec.questionId]
    const qTotal = qEval ? computeQuestionTotalHalfMarks(qEval, spec) : null
    if (qTotal === null) pendingQuestions.push(spec.questionId)
    else awarded += qTotal
  }

  return {
    awarded: pendingQuestions.length === 0 ? awarded : null,
    max,
    pendingQuestions,
  }
}

export type _UnusedSnapshot = StudentReportSnapshot
