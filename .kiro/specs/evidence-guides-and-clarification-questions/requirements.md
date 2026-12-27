# Requirements Document

## Introduction

HireVlo screens resumes against job criteria and later asks shortlisted candidates to answer voice questions. Two problems reduce the quality of the shortlist across every hiring domain (retail, care, sales, finance, engineering and others):

1. Screening can report "no evidence" or a gap for a criterion that the resume shows in different words. Today the local matcher compares words literally, and a fixed synonym list would only suit a few domains.
2. When a promising resume leaves a criterion unanswered, nothing lets the candidate supply that missing information.

This feature adds two connected capabilities, both derived from each job's own criteria so that they work in any domain:

- **Evidence guide.** While preparing the job profile, the Job Setup Agent drafts, for each criterion, what counts as evidence, including equivalent wordings, titles and activities. The hiring manager approves the guide with the profile, and screening uses it.
- **Clarification questions.** After a candidate is shortlisted, the voice round adds a small set of follow-up questions about the criteria the resume left unknown. A candidate with no unknowns gets no extra questions, and their voice round is identical to today's.

Assumptions to review:

- The wording of each clarification question comes from the hiring-manager-approved evidence guide, so every candidate with the same unknown is asked the same question. Per candidate, the system only selects which approved questions apply.
- The recruiter confirms the selected clarification questions for each candidate before the candidate link is issued.
- Clarification answers add clearly labelled evidence for reviewers. They never change the averaged core score, never rank finalists by themselves and never reject anyone.
- At most three clarification questions are added per candidate.
- All existing rules stay: agents prepare, people decide, nothing is sent without approval, and no agent calls candidates.

## Glossary

- **Hiring_System**: The HireVlo application, including its backend, workers and staff and candidate screens.
- **Job_Setup_Agent**: The agent that drafts the job profile and hiring plan for the hiring manager to approve.
- **Screening_Agent**: The evaluator that compares a verified resume with the approved job criteria and produces findings. Scores, coverage and recommendations are still computed by rules.
- **Assessment_Design_Agent**: The agent that drafts voice questions and other round content for the hiring manager to approve.
- **Hiring_Manager**: The staff role that approves job profiles and question sets.
- **Recruiter**: The staff role that screens candidates, issues candidate links and decides on candidates.
- **Candidate**: A person who applied to an opening.
- **Criterion**: A mandatory qualification or competency in the approved job profile.
- **Evidence_Guide**: A per-job list, one entry per criterion, of what counts as evidence for that criterion, written from the job's own text. Each entry holds equivalent wordings and a Clarification_Prompt.
- **Guide_Entry**: The Evidence_Guide record for one criterion.
- **Clarification_Prompt**: One short factual question, approved by the Hiring_Manager as part of a Guide_Entry, that asks a candidate for the missing evidence for that criterion.
- **Unknown**: A criterion whose screening finding is insufficient or conflicting evidence. A demonstrated gap is not an Unknown.
- **Core_Question**: A voice question from the question set approved by the Hiring_Manager and given to every candidate in the round.
- **Clarification_Question**: A Clarification_Prompt selected for one candidate because of an Unknown and added to that candidate's voice round.
- **Clarification_Set**: The Clarification_Questions selected for one candidate, from zero to three.
- **Voice_Round**: The asynchronous round where a candidate records spoken answers, or written answers where text mode applies.
- **Approvals_Inbox**: The staff screen where prepared work waits for a person to approve, edit or discard it.
- **Screening_Result**: The stored output of screening, with findings, cited evidence, score, coverage and recommendation.
- **Core_Score**: The averaged score of approved Core_Question evaluations used on the Finalists tab.

## Requirements

### Requirement 1: Draft an evidence guide while setting up the job

**User Story:** As a Hiring_Manager, I want each criterion to come with a clear description of what counts as evidence, so that screening recognises the same skill described in different words in my domain.

#### Acceptance Criteria

1. WHEN the Job_Setup_Agent drafts a job profile, THE Hiring_System SHALL draft one Guide_Entry for each mandatory qualification and each competency in the draft.
2. THE Hiring_System SHALL draft each Guide_Entry only from the job's own notes and criteria and the general meaning of the role, with no fixed list of terms for any particular domain.
3. THE Hiring_System SHALL store in each Guide_Entry the equivalent wordings, titles or activities that would show the criterion, and one Clarification_Prompt.
4. THE Hiring_System SHALL limit each Clarification_Prompt to one question that asks for a fact, not an opinion or a personal characteristic.
5. IF the Job_Setup_Agent fails to produce a Guide_Entry, THEN THE Hiring_System SHALL leave that Guide_Entry empty and SHALL keep the draft available for manual completion.

### Requirement 2: Review and approve the evidence guide

**User Story:** As a Hiring_Manager, I want to review and change the evidence guide before it is used, so that only wording I agree with affects candidates.

#### Acceptance Criteria

1. THE Hiring_System SHALL let the Hiring_Manager edit, add and remove equivalent wordings and edit each Clarification_Prompt in a draft Guide_Entry.
2. WHEN the Hiring_Manager approves a job profile, THE Hiring_System SHALL store the Evidence_Guide as part of that approved version.
3. THE Hiring_System SHALL keep an approved Evidence_Guide unchanged for that profile version.
4. WHEN the Hiring_Manager starts a profile revision, THE Hiring_System SHALL copy the active Evidence_Guide into the new draft.
5. WHEN a revised profile is approved, THE Hiring_System SHALL flag pending screening recommendations made under the earlier guide for re-screening, as it does for changed criteria.
6. WHERE a job profile was approved without an Evidence_Guide, THE Hiring_System SHALL screen and run the Voice_Round as it did before this feature existed.

### Requirement 3: Use the evidence guide during screening

**User Story:** As a Recruiter, I want screening to recognise equivalent wording, so that good candidates are not marked as having no evidence.

#### Acceptance Criteria

1. WHEN the Screening_Agent evaluates a criterion that has a Guide_Entry, THE Hiring_System SHALL give the Screening_Agent that Guide_Entry as a reference.
2. WHEN a finding depends on a Guide_Entry, THE Hiring_System SHALL require the finding to cite the resume excerpt that shows the evidence.
3. THE Hiring_System SHALL record on each such finding which Guide_Entry wording was matched.
4. THE Hiring_System SHALL compute scores, coverage and recommendations by rules, with no change to the scoring rules.
5. THE Hiring_System SHALL show a Recruiter the matched wording and the cited excerpt together.
6. IF a resume says nothing about a criterion, THEN THE Hiring_System SHALL record the criterion as insufficient evidence and SHALL NOT record it as a demonstrated gap because of the Evidence_Guide.

### Requirement 4: Identify unknowns for each shortlisted candidate

**User Story:** As a Recruiter, I want to know which criteria are still unknown for a shortlisted candidate, so that follow-up asks only about what is missing.

#### Acceptance Criteria

1. WHEN a Recruiter records an approved shortlist decision for a candidate, THE Hiring_System SHALL list that candidate's Unknowns from the latest Screening_Result.
2. THE Hiring_System SHALL exclude from the Unknown list every criterion with a met, partially met or demonstrated gap finding.
3. WHERE a criterion has no Guide_Entry, THE Hiring_System SHALL exclude it from the Unknown list.
4. THE Hiring_System SHALL exclude every preferred qualification from the Unknown list.
5. IF a candidate has no Unknowns, THEN THE Hiring_System SHALL create an empty Clarification_Set and SHALL create no proposal for that candidate.

### Requirement 5: Select clarification questions with one rule for everyone

**User Story:** As a Hiring_Manager, I want every candidate in the same situation to be asked the same thing, so that the round is consistent and fair.

#### Acceptance Criteria

1. WHEN a candidate has one or more Unknowns, THE Hiring_System SHALL propose a Clarification_Set containing the Clarification_Prompt of each Unknown, ordered by mandatory criteria first and then by competency weight.
2. THE Hiring_System SHALL limit a Clarification_Set to three Clarification_Questions.
3. WHERE a candidate has more than three Unknowns, THE Hiring_System SHALL keep the first three in the order defined in criterion 5.1 and SHALL tell the Recruiter how many Unknowns were not asked.
4. THE Hiring_System SHALL use the approved text of the Clarification_Prompt without rewording it for an individual candidate.
5. THE Hiring_System SHALL store with each Clarification_Question the criterion, the Unknown it came from and the Screening_Result it was based on.
6. IF the total of Core_Questions and Clarification_Questions would exceed the maximum number of questions allowed in a Voice_Round, THEN THE Hiring_System SHALL reduce the Clarification_Set until the total fits.

### Requirement 6: Recruiter confirms each clarification set before sending

**User Story:** As a Recruiter, I want to confirm which follow-up questions a candidate receives, so that nothing reaches a candidate without a person approving it.

#### Acceptance Criteria

1. WHEN a non-empty Clarification_Set is proposed, THE Hiring_System SHALL place it in the Approvals_Inbox together with the criterion and cited screening evidence for each question.
2. THE Hiring_System SHALL let the Recruiter approve, remove a question from, or discard the Clarification_Set.
3. WHILE a Clarification_Set awaits approval, THE Hiring_System SHALL NOT issue the candidate's Voice_Round link.
4. WHEN the Recruiter issues the candidate link for a candidate whose Clarification_Set is empty or discarded, THE Hiring_System SHALL issue the link with Core_Questions only.
5. IF the screening evidence a Clarification_Set was based on changes, THEN THE Hiring_System SHALL retire that proposal and prepare it again.
6. THE Hiring_System SHALL NOT let the Recruiter change the wording of a Clarification_Question.
7. WHEN the Recruiter approves a Clarification_Set, THE Hiring_System SHALL record the Recruiter's name and time in the audit history.

### Requirement 7: Candidate answers clarification questions in the same voice round

**User Story:** As a Candidate, I want any follow-up questions to appear in the same session as my other answers, so that I complete everything in one place.

#### Acceptance Criteria

1. WHEN a Candidate opens the Voice_Round link, THE Hiring_System SHALL present the Core_Questions followed by the approved Clarification_Questions in one session.
2. THE Hiring_System SHALL label each Clarification_Question as a follow-up about the Candidate's application.
3. THE Hiring_System SHALL apply to each Clarification_Question the same identity checks, preparation time, recording limits and re-recording rules as a Core_Question.
4. WHERE the Candidate's session uses written answers, THE Hiring_System SHALL accept written answers to Clarification_Questions.
5. WHEN a Candidate resumes the session using the same link, THE Hiring_System SHALL show the saved state of every question, including Clarification_Questions.
6. WHEN a Clarification_Set is empty, THE Hiring_System SHALL show the Candidate the same Voice_Round screens and instructions as before this feature existed.
7. THE Hiring_System SHALL NOT change a Candidate's Clarification_Set after the Candidate has started the session.

### Requirement 8: Keep clarification answers apart from the core score

**User Story:** As a Hiring_Manager, I want follow-up answers to inform reviewers without distorting the comparison between candidates, so that rankings remain comparable.

#### Acceptance Criteria

1. THE Hiring_System SHALL compute the Core_Score from Core_Question evaluations only.
2. THE Hiring_System SHALL NOT count Clarification_Question answers in the Finalists tab average or in the recommendation of up to three candidates.
3. WHEN a Clarification_Question answer is transcribed, THE Hiring_System SHALL evaluate the answer against its criterion and its Guide_Entry and SHALL cite the transcript text that supports the evaluation.
4. THE Hiring_System SHALL show reviewers each clarification answer in a section separate from Core_Questions, labelled with its criterion and showing the earlier Unknown.
5. THE Hiring_System SHALL NOT reject or advance a Candidate automatically because of a clarification answer.
6. IF a Candidate leaves a Clarification_Question unanswered, THEN THE Hiring_System SHALL record the question as unanswered and SHALL NOT lower the Candidate's Core_Score.
7. IF the transcription or evaluation of a clarification answer fails, THEN THE Hiring_System SHALL show the answer to the reviewer without an evaluation and SHALL NOT block the Core_Score.

### Requirement 9: Fairness and consistency

**User Story:** As a Hiring_Manager, I want to be sure that follow-up questions are asked on a consistent basis, so that the process is defensible.

#### Acceptance Criteria

1. THE Hiring_System SHALL select Clarification_Questions using only Unknowns and the approved Evidence_Guide.
2. THE Hiring_System SHALL NOT use a Candidate's name, gender, age, college, nationality or other personal characteristic when selecting Clarification_Questions.
3. WHEN two candidates in the same opening have the same Unknowns, THE Hiring_System SHALL select the same Clarification_Questions in the same order for both.
4. THE Hiring_System SHALL store, for each Clarification_Set, the Unknowns it was based on and the guide version used, so that any selection can be explained later.
5. IF the text of a drafted Clarification_Prompt asks about a personal characteristic such as age, family status, religion, health or nationality, THEN THE Hiring_System SHALL reject the draft Guide_Entry and SHALL ask for a different question.

### Requirement 10: Failure handling and operations

**User Story:** As a Recruiter, I want hiring to carry on when this feature cannot do its part, so that candidates are never blocked by an agent failure.

#### Acceptance Criteria

1. IF the Hiring_System cannot prepare a Clarification_Set, THEN THE Hiring_System SHALL let the Recruiter issue the Voice_Round link with Core_Questions only and SHALL show why no set was prepared.
2. WHERE the agents are switched off, THE Hiring_System SHALL behave as it did before this feature existed.
3. WHILE agents are paused for the opening or for the whole system, THE Hiring_System SHALL prepare no new Evidence_Guide or Clarification_Set.
4. WHERE an agent runs in shadow mode, THE Hiring_System SHALL store its Evidence_Guide or Clarification_Set output for comparison and SHALL show it to nobody.
5. THE Hiring_System SHALL record the model calls made by this feature in the existing usage and cost reporting.

### Requirement 11: Privacy and erasure

**User Story:** As a Candidate, I want my follow-up answers handled like all my other data, so that my privacy rights apply to them.

#### Acceptance Criteria

1. WHEN the consent step is shown, THE Hiring_System SHALL tell the Candidate that follow-up questions may be included and that they relate to the application.
2. WHEN a Candidate is erased, THE Hiring_System SHALL delete that Candidate's Clarification_Sets, recordings, transcripts and evaluations of clarification answers.
3. THE Hiring_System SHALL send to a model only the information that existing screening and answer-review calls send, and SHALL exclude contact fields and explicit personal identifiers.

### Requirement 12: Evaluation across hiring domains

**User Story:** As a product owner, I want evidence that this works outside software engineering, so that the improvement is real for all customers.

#### Acceptance Criteria

1. THE Hiring_System SHALL include evaluation cases for the Evidence_Guide and Clarification_Set from at least four hiring domains, of which at most one is software engineering.
2. THE Hiring_System SHALL include in the evaluation cases a resume that states a criterion in different words from the job text, a resume that is silent on a criterion, and a resume that has no Unknowns.
3. THE Hiring_System SHALL include in the evaluation cases a pair of resumes that differ only in personal characteristics and SHALL require the same Clarification_Set for both.
4. THE Hiring_System SHALL report the share of equivalent-wording cases that are correctly recognised and the share of silent cases that are wrongly recorded as a demonstrated gap.
5. WHERE evaluation uses a billed model, THE Hiring_System SHALL stop starting new cases once a configured cost limit is reached.
