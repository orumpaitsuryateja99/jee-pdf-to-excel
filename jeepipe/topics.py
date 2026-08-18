"""Deterministic, offline topic classification against a JEE syllabus taxonomy.

Scoring is weighted-keyword with *negative* evidence, and a question is only
labelled when the best topic beats the runner-up by a margin.  Anything below
threshold is returned as "Unclassified" and flagged for manual review rather
than being guessed.
"""
from __future__ import annotations

import re
from typing import Iterable

from .config import CONFIG

UNCLASSIFIED = "Unclassified (needs review)"

# topic -> (strong terms, weak terms, blocking terms)
TAXONOMY: dict[str, dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]] = {
    "Physics": {
        "Units and Measurements": (("dimensional formula", "least count", "vernier", "screw gauge", "percentage error", "significant figure"), ("error", "measurement", "dimension"), ()),
        "Kinematics": (("projectile", "displacement-time", "velocity-time graph", "relative velocity"), ("acceleration", "velocity", "displacement", "trajectory"), ("charge", "capacitor")),
        "Laws of Motion": (("free body", "friction coefficient", "banking of road", "pseudo force"), ("friction", "normal reaction", "inclined plane", "tension"), ()),
        "Work Power Energy": (("work-energy theorem", "conservative force", "power delivered"), ("kinetic energy", "potential energy", "work done"), ()),
        "Centre of Mass and Collisions": (("coefficient of restitution", "centre of mass", "perfectly inelastic"), ("collision", "momentum conservation", "recoil"), ()),
        "Rotational Motion": (("moment of inertia", "angular momentum", "torque about", "rolling without slipping", "radius of gyration"), ("angular velocity", "rotation", "flywheel"), ()),
        "Gravitation": (("escape velocity", "orbital velocity", "gravitational potential", "kepler"), ("satellite", "gravitation"), ()),
        "Properties of Solids and Liquids": (("young's modulus", "bulk modulus", "surface tension", "viscosity", "bernoulli", "capillary", "terminal velocity"), ("elastic", "stress", "strain", "fluid"), ()),
        "Thermodynamics": (("carnot", "isothermal", "adiabatic", "first law of thermodynamics", "efficiency of engine", "entropy"), ("heat engine", "internal energy", "thermodynamic process"), ()),
        "Kinetic Theory of Gases": (("mean free path", "degrees of freedom", "rms speed", "equipartition"), ("ideal gas", "molar specific heat"), ()),
        "Oscillations": (("simple harmonic", "time period of oscillation", "damped oscillation", "resonance frequency"), ("spring constant", "pendulum", "amplitude"), ()),
        "Waves": (("beat frequency", "doppler effect", "standing wave", "organ pipe", "wave equation"), ("wavelength", "sound", "harmonic"), ()),
        "Electrostatics": (("gauss law", "electric dipole", "electric flux", "equipotential", "capacitance of a", "parallel plate capacitor"), ("electric field", "charge", "capacitor", "potential difference"), ()),
        "Current Electricity": (("kirchhoff", "wheatstone", "potentiometer", "drift velocity", "meter bridge", "internal resistance"), ("resistance", "resistivity", "ammeter", "voltmeter", "current"), ()),
        "Moving Charges and Magnetism": (("biot-savart", "ampere's circuital", "cyclotron", "magnetic moment", "solenoid"), ("magnetic field", "lorentz force"), ()),
        "Magnetism and Matter": (("hysteresis", "ferromagnetic", "paramagnetic", "diamagnetic", "susceptibility"), ("magnetisation", "bar magnet"), ()),
        "Electromagnetic Induction": (("faraday's law", "lenz", "mutual inductance", "self inductance", "induced emf"), ("flux change", "inductor"), ()),
        "Alternating Current": (("lc oscillation", "power factor", "resonant frequency of the circuit", "rms current", "impedance"), ("ac source", "reactance", "transformer"), ()),
        "Electromagnetic Waves": (("displacement current", "poynting", "electromagnetic spectrum"), ("em wave",), ()),
        "Ray Optics": (("lens maker", "total internal reflection", "refractive index of the prism", "magnifying power", "mirror formula"), ("prism", "lens", "mirror", "refraction"), ()),
        "Wave Optics": (("young's double slit", "fringe width", "diffraction minimum", "brewster", "polaris"), ("interference", "diffraction", "coherent"), ()),
        "Dual Nature and Photoelectric Effect": (("photoelectric", "work function", "de broglie", "stopping potential", "threshold frequency"), ("photon", "quantum"), ()),
        "Atoms and Nuclei": (("bohr", "rydberg", "binding energy per nucleon", "radioactive decay", "half life", "mass defect"), ("nucleus", "isotope", "alpha particle"), ()),
        "Semiconductors and Electronics": (("p-n junction", "zener", "logic gate", "transistor", "common emitter", "rectifier", "truth table"), ("diode", "semiconductor", "doping"), ()),
        "Communication Systems": (("modulation index", "amplitude modulation", "sky wave", "carrier wave"), ("bandwidth", "antenna"), ()),
    },
    "Chemistry": {
        "Some Basic Concepts of Chemistry": (("mole fraction", "empirical formula", "limiting reagent", "molarity", "molality", "stoichiometr"), ("molecular mass", "percentage composition"), ()),
        "Atomic Structure": (("quantum number", "orbital angular momentum", "aufbau", "hund", "heisenberg", "de broglie wavelength of electron"), ("electronic configuration", "orbital", "shell"), ()),
        "Chemical Bonding": (("hybridisation", "hybridization", "vsepr", "bond order", "molecular orbital", "dipole moment of the molecule", "resonance structure"), ("bond angle", "lone pair", "covalent"), ()),
        "States of Matter": (("van der waals equation", "compressibility factor", "critical temperature", "vapour pressure of the gas"), ("ideal gas equation", "partial pressure"), ()),
        "Thermodynamics (Chemical)": (("enthalpy of formation", "gibbs free energy", "hess's law", "bond dissociation enthalpy", "entropy change"), ("enthalpy", "spontaneous", "calorimeter"), ()),
        "Equilibrium": (("le chatelier", "equilibrium constant", "buffer solution", "solubility product", "common ion effect", "degree of dissociation", "ph of"), ("acid", "base", "ionisation"), ()),
        "Redox and Electrochemistry": (("nernst", "standard electrode potential", "electrolysis", "faraday's law of electrolysis", "galvanic", "cell potential", "conductivity of the solution"), ("oxidation state", "redox", "anode", "cathode"), ()),
        "Chemical Kinetics": (("rate constant", "order of the reaction", "half-life of the reaction", "arrhenius", "activation energy", "rate law"), ("rate of reaction", "catalyst"), ()),
        "Solutions": (("raoult", "colligative", "osmotic pressure", "van't hoff factor", "elevation in boiling point", "depression in freezing"), ("mole fraction", "molality"), ()),
        "Surface Chemistry": (("freundlich", "adsorption isotherm", "colloid", "tyndall", "micelle", "emulsion"), ("adsorption", "catalysis"), ()),
        "Periodic Table and Periodicity": (("ionisation enthalpy", "electron gain enthalpy", "electronegativity", "atomic radius order", "diagonal relationship"), ("periodic", "group", "period"), ()),
        "s-Block Elements": (("alkali metal", "alkaline earth", "sodium carbonate", "plaster of paris", "lithium"), ("caustic soda", "quick lime"), ()),
        "p-Block Elements": (("interhalogen", "borax", "silicone", "allotrope", "xenon", "oxoacid", "diborane"), ("halogen", "noble gas", "boron", "nitrogen family"), ()),
        "d- and f-Block Elements": (("lanthanoid contraction", "actinoid", "transition metal", "potassium dichromate", "kmno4", "magnetic moment of the complex"), ("transition element", "oxidation states of"), ()),
        "Coordination Compounds": (("crystal field", "ligand", "coordination number", "isomer of the complex", "spectrochemical", "chelate", "edta", "wernerd"), ("complex ion", "octahedral", "tetrahedral"), ()),
        "Hydrogen and its Compounds": (("hydrogen peroxide", "heavy water", "hydride", "hardness of water"), ("hydrogen",), ()),
        "Environmental Chemistry": (("photochemical smog", "ozone hole", "bod", "greenhouse gas"), ("pollution", "pollutant"), ()),
        "Purification and Characterisation": (("kjeldahl", "duma", "chromatograph", "carius"), ("distillation", "sublimation"), ()),
        "Basic Organic Chemistry": (("inductive effect", "hyperconjugation", "carbocation stability", "resonance effect", "electrophile", "nucleophile", "iupac name"), ("mesomeric", "free radical stability"), ()),
        "Hydrocarbons": (("markovnikov", "ozonolysis", "wurtz", "friedel-craft", "aromaticity", "huckel"), ("alkene", "alkyne", "alkane", "benzene"), ()),
        "Haloalkanes and Haloarenes": (("sn1", "sn2", "swarts", "finkelstein", "grignard reagent preparation"), ("alkyl halide", "aryl halide"), ()),
        "Alcohols Phenols and Ethers": (("reimer-tiemann", "kolbe", "williamson", "lucas test"), ("phenol", "alcohol", "ether"), ()),
        "Aldehydes Ketones and Acids": (("aldol", "cannizzaro", "tollens", "fehling", "haloform", "clemmensen", "wolff-kishner", "hvz"), ("carbonyl", "aldehyde", "ketone", "carboxylic acid"), ()),
        "Amines and Diazonium Salts": (("hofmann", "carbylamine", "gabriel", "sandmeyer", "diazonium", "coupling reaction"), ("amine", "aniline"), ()),
        "Biomolecules": (("anomer", "peptide bond", "zwitterion", "nucleotide", "glycosidic", "denaturation"), ("carbohydrate", "protein", "enzyme", "vitamin", "dna"), ()),
        "Polymers": (("ziegler-natta", "condensation polymer", "copolymer", "vulcanis"), ("polymer", "monomer", "nylon", "teflon"), ()),
        "Chemistry in Everyday Life": (("antipyretic", "antihistamine", "antiseptic", "tranquilizer", "detergent"), ("drug", "medicine"), ()),
        "Metallurgy": (("froth flotation", "zone refining", "mond process", "van arkel", "ellingham", "calcination", "roasting"), ("ore", "smelting", "extraction of metal"), ()),
        "Qualitative and Salt Analysis": (("brown ring", "borax bead", "lassaigne"), ("precipitate with", "flame test"), ()),
        "Nuclear and Solid State Chemistry": (("unit cell", "bragg", "packing efficiency", "schottky", "frenkel", "close packing"), ("crystal lattice", "coordination number of the lattice"), ()),
    },
    "Mathematics": {
        "Sets Relations and Functions": (("equivalence relation", "one-one and onto", "domain of the function", "range of the function", "bijective"), ("relation", "function", "set"), ()),
        "Complex Numbers": (("argand", "modulus of the complex", "cube root of unity", "de moivre", "conjugate of"), ("complex number", "imaginary"), ()),
        "Quadratic Equations": (("discriminant", "roots of the equation", "sum and product of the roots", "common root"), ("quadratic", "polynomial equation"), ()),
        "Matrices and Determinants": (("adjoint", "determinant of", "singular matrix", "cramer", "characteristic equation", "trace of the matrix"), ("matrix", "inverse of the matrix"), ()),
        "Permutations and Combinations": (("number of ways", "arrangement of the letters", "selection of", "derangement"), ("permutation", "combination"), ()),
        "Binomial Theorem": (("binomial expansion", "coefficient of x", "middle term", "general term of the expansion"), ("binomial",), ()),
        "Sequences and Series": (("arithmetic progression", "geometric progression", "harmonic mean", "sum to n terms", "arithmetico"), ("series", "progression", "common difference", "common ratio"), ()),
        "Limits Continuity and Differentiability": (("l'hospital", "left hand limit", "continuous at x", "differentiable at", "rolle", "lagrange mean value"), ("limit", "continuity", "derivative exists"), ()),
        "Differentiation and Applications": (("maxima and minima", "rate of change", "tangent and normal", "monotonic", "increasing function", "second derivative test"), ("differentiate", "dy/dx", "critical point"), ()),
        "Integral Calculus": (("definite integral", "indefinite integral", "integration by parts", "partial fraction integration", "area bounded by"), ("integral", "antiderivative", "∫"), ()),
        "Differential Equations": (("order and degree", "integrating factor", "homogeneous differential", "variable separable"), ("differential equation", "dy/dx ="), ()),
        "Coordinate Geometry - Straight Lines": (("angle bisector of the lines", "family of lines", "foot of perpendicular", "concurrent lines"), ("straight line", "slope", "locus of the point"), ()),
        "Circles": (("director circle", "radical axis", "common chord", "tangent to the circle", "orthogonal circles"), ("circle", "radius of the circle", "centre of the circle"), ()),
        "Conic Sections": (("latus rectum", "eccentricity", "directrix", "asymptote", "focal chord"), ("parabola", "ellipse", "hyperbola", "focus"), ()),
        "Three Dimensional Geometry": (("direction cosine", "direction ratio", "shortest distance between the lines", "skew lines", "plane passing through"), ("3d", "line and plane", "coplanar"), ()),
        "Vector Algebra": (("scalar triple product", "vector triple product", "cross product", "dot product", "coplanar vectors"), ("vector", "unit vector", "position vector"), ()),
        "Statistics": (("standard deviation", "variance of the data", "mean deviation", "median of the", "mode of the"), ("mean", "frequency distribution"), ()),
        "Probability": (("conditional probability", "bayes", "binomial distribution", "mutually exclusive", "independent events", "random variable"), ("probability", "die is thrown", "coin is tossed"), ()),
        "Trigonometry": (("trigonometric equation", "general solution", "inverse trigonometric", "height and distance", "sine rule", "cosine rule"), ("sin", "cos", "tan", "triangle"), ()),
        "Mathematical Reasoning": (("contrapositive", "converse of the statement", "tautology", "negation of the statement"), ("statement p", "logical"), ()),
        "Mathematical Induction": (("principle of mathematical induction",), ("induction",), ()),
    },
}


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def classify(subject: str, text: str, options: Iterable[str] = ()) -> tuple[str, float]:
    """Return (topic, confidence). Confidence 0 means 'not classified'."""
    table = TAXONOMY.get(subject)
    if not table or not text:
        return UNCLASSIFIED, 0.0
    hay = _normalise(text + " " + " ".join(options))
    scores: dict[str, float] = {}
    for topic, (strong, weak, block) in table.items():
        if any(b in hay for b in block):
            continue
        s = 0.0
        for term in strong:
            if term in hay:
                s += 3.0
        for term in weak:
            if term in hay:
                s += 1.0
        if s:
            scores[topic] = s
    if not scores:
        return UNCLASSIFIED, 0.0
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best, best_score = ranked[0]
    runner = ranked[1][1] if len(ranked) > 1 else 0.0
    if best_score < CONFIG.topic_min_score or (best_score - runner) < CONFIG.topic_min_margin:
        return UNCLASSIFIED, round(best_score, 2)
    return best, round(best_score, 2)


def all_topics() -> dict[str, list[str]]:
    return {subj: sorted(t) for subj, t in TAXONOMY.items()}
